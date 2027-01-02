"""Real S3v4 (MinIO/S3) and Alibaba Cloud OSS V4 presigned URL ObjectStore adapters.

Generates standard query-string presigned URLs directly accepted by MinIO / S3
(AWS4-HMAC-SHA256) and Alibaba Cloud OSS (OSS4-HMAC-SHA256) using Python stdlib
cryptographic primitives only. For multipart uploads (size > part_size), initiates
a real server-side multipart upload (?uploads) and signs each part URL with the
server-returned UploadId. Single-part uploads use a direct presigned PUT URL.
Long-term credentials stay strictly server-side.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any
from xml.etree import ElementTree

from ..base import Problem, digest, now, require, uid
from ..contracts import (
    DEFAULT_PART_SIZE,
    DEFAULT_SIGNED_TTL_MS,
    SAFE_ID_RE,
    DownloadGrant,
    FileRecord,
    PartItem,
    PartManifest,
    UploadRequest,
    UploadSession,
    _validate_sha256,
    _validate_tenant_key,
)

MAX_PRESIGN_SECONDS = 3600
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

HttpRequestFn = Callable[[str, str, dict[str, str], bytes, float], tuple[int, bytes]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> Any:
        return None


def default_http_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes = b"",
    timeout: float = 15.0,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as err:
        try:
            return int(err.code), err.read(256 * 1024)
        finally:
            err.close()
    except (OSError, urllib.error.URLError) as exc:
        raise Problem("连接对象存储初始化分片上传失败。", 502) from exc


def parse_upload_id_xml(raw: bytes) -> str:
    require(bool(raw) and b"<!DOCTYPE" not in raw.upper() and b"<!ENTITY" not in raw.upper(), "对象存储返回了无效的 XML。", 502)
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise Problem("无法解析对象存储返回的分片初始化 XML。", 502) from exc
    for elem in root.iter():
        if elem.tag == "UploadId" or elem.tag.endswith("}UploadId"):
            text = (elem.text or "").strip()
            if text:
                return text
    raise Problem("对象存储初始化响应缺少 UploadId。", 502)


def build_complete_multipart_xml(manifest: PartManifest) -> bytes:
    require(bool(manifest.parts), "分片清单不能为空。", 400)
    ordered = sorted(manifest.parts, key=lambda item: item.part_number)
    require(
        [item.part_number for item in ordered] == list(range(1, len(ordered) + 1)),
        "分片编号不连续。",
        409,
    )
    require(all(item.etag.strip() for item in ordered), "缺少对象存储返回的分片 ETag。", 409)
    root = ElementTree.Element("CompleteMultipartUpload")
    for item in ordered:
        part = ElementTree.SubElement(root, "Part")
        ElementTree.SubElement(part, "PartNumber").text = str(item.part_number)
        ElementTree.SubElement(part, "ETag").text = item.etag.strip()
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def _utc_datetime(at: datetime.datetime | None = None) -> datetime.datetime:
    if at is None:
        return datetime.datetime.now(datetime.UTC)
    if at.tzinfo is None:
        return at.replace(tzinfo=datetime.UTC)
    return at.astimezone(datetime.UTC)


def _encode_uri_component(value: str, *, safe: str = "-_.~") -> str:
    return urllib.parse.quote(value, safe=safe)


def _canonical_query(params: dict[str, str], *, omit_empty_equals: bool = False) -> str:
    pairs = sorted((_encode_uri_component(k), _encode_uri_component(v)) for k, v in params.items())
    if omit_empty_equals:
        return "&".join(f"{k}={v}" if v != "" else k for k, v in pairs)
    return "&".join(f"{k}={v}" for k, v in pairs)


def _clamp_expires_seconds(expires_in_ms: int) -> int:
    seconds = max(1, expires_in_ms // 1000)
    require(seconds <= MAX_PRESIGN_SECONDS, f"签名 URL 有效期不能超过 {MAX_PRESIGN_SECONDS} 秒。", 400)
    return seconds


class S3V4ObjectStore:
    """AWS Signature Version 4 adapter for MinIO and S3-compatible object stores."""

    backend = "minio"

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key_id: str,
        access_key_secret: str,
        region: str = "us-east-1",
        path_style: bool = True,
        public_endpoint: str = "",
        request_fn: HttpRequestFn | None = None,
        timeout: float = 15.0,
    ) -> None:
        parsed = urllib.parse.urlparse(endpoint)
        require(parsed.scheme in ("http", "https") and bool(parsed.hostname), "MinIO/S3 端点格式无效。", 400)
        require(bool(bucket) and bool(SAFE_ID_RE.fullmatch(bucket)), "Bucket 名称无效。", 400)
        require(bool(access_key_id) and bool(access_key_secret), "缺少服务端 MinIO/S3 凭据。", 400)
        self.endpoint = endpoint.rstrip("/")
        self.public_endpoint = (public_endpoint or endpoint).rstrip("/")
        self.bucket = bucket
        self.region = region or "us-east-1"
        self.path_style = path_style
        self._access_key_id = access_key_id
        self._access_key_secret = access_key_secret
        self._request_fn: HttpRequestFn = request_fn or default_http_request
        self._timeout = timeout

    def __repr__(self) -> str:
        return (
            f"S3V4ObjectStore(backend={self.backend!r}, bucket={self.bucket!r}, "
            f"region={self.region!r}, path_style={self.path_style!r})"
        )

    def _signing_key(self, date_stamp: str) -> bytes:
        k_date = _hmac_sha256(("AWS4" + self._access_key_secret).encode(), date_stamp)
        k_region = _hmac_sha256(k_date, self.region)
        k_service = _hmac_sha256(k_region, "s3")
        return _hmac_sha256(k_service, "aws4_request")

    def _resolve_target(self, base_endpoint: str, object_key: str) -> tuple[str, str, str]:
        parsed = urllib.parse.urlparse(base_endpoint)
        clean_key = object_key.lstrip("/")
        encoded_key = _encode_uri_component(clean_key, safe="/-_.~")
        if self.path_style:
            host = parsed.netloc
            canonical_uri = f"/{_encode_uri_component(self.bucket)}/{encoded_key}"
        else:
            host = parsed.netloc if parsed.netloc.startswith(self.bucket + ".") else f"{self.bucket}.{parsed.netloc}"
            canonical_uri = f"/{encoded_key}"
        return parsed.scheme, host, canonical_uri

    def sign_headers(
        self,
        method: str,
        object_key: str,
        *,
        query_params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
        now_dt: datetime.datetime | None = None,
    ) -> tuple[str, dict[str, str]]:
        method_upper = method.upper()
        dt = _utc_datetime(now_dt)
        amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = dt.strftime("%Y%m%d")
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        scheme, host, canonical_uri = self._resolve_target(self.endpoint, object_key)
        payload_hash = hashlib.sha256(body).hexdigest() if body else EMPTY_SHA256

        header_map: dict[str, str] = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        for key, value in (headers or {}).items():
            header_map[key.lower()] = value.strip()

        sorted_keys = sorted(header_map)
        canonical_headers = "".join(f"{k}:{header_map[k]}\n" for k in sorted_keys)
        signed_headers = ";".join(sorted_keys)
        canonical_qs = _canonical_query(query_params or {})
        canonical_request = (
            f"{method_upper}\n{canonical_uri}\n{canonical_qs}\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            ]
        )
        signature = hmac.new(self._signing_key(date_stamp), string_to_sign.encode(), hashlib.sha256).hexdigest()
        auth_header = (
            f"AWS4-HMAC-SHA256 Credential={self._access_key_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        out_headers = {
            "Host": host,
            "x-amz-date": amz_date,
            "x-amz-content-sha256": payload_hash,
            "Authorization": auth_header,
        }
        if "content-type" in header_map:
            out_headers["Content-Type"] = header_map["content-type"]
        qs_suffix = "?" + _canonical_query(query_params or {}, omit_empty_equals=True) if query_params else ""
        return f"{scheme}://{host}{canonical_uri}{qs_suffix}", out_headers

    def initiate_multipart_upload(
        self,
        object_key: str,
        *,
        mime: str = "application/octet-stream",
        now_dt: datetime.datetime | None = None,
    ) -> str:
        url, headers = self.sign_headers(
            "POST",
            object_key,
            query_params={"uploads": ""},
            headers={"Content-Type": mime},
            body=b"",
            now_dt=now_dt,
        )
        status, raw = self._request_fn("POST", url, headers, b"", self._timeout)
        require(200 <= status < 300, f"S3/MinIO CreateMultipartUpload 返回 HTTP {status}。", 502)
        return parse_upload_id_xml(raw)

    def presign_url(
        self,
        method: str,
        object_key: str,
        *,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
        query_params: dict[str, str] | None = None,
        now_dt: datetime.datetime | None = None,
    ) -> tuple[str, int]:
        method_upper = method.upper()
        require(method_upper in ("GET", "PUT", "HEAD", "DELETE"), "不支持的对象存储 HTTP 方法。", 400)
        expires_sec = _clamp_expires_seconds(expires_in_ms)
        dt = _utc_datetime(now_dt)
        amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = dt.strftime("%Y%m%d")
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        scheme, host, canonical_uri = self._resolve_target(self.public_endpoint, object_key)

        params: dict[str, str] = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self._access_key_id}/{scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(expires_sec),
            "X-Amz-SignedHeaders": "host",
        }
        if query_params:
            for key, value in query_params.items():
                params[str(key)] = str(value)

        canonical_qs = _canonical_query(params)
        canonical_headers = f"host:{host}\n"
        canonical_request = (
            f"{method_upper}\n{canonical_uri}\n{canonical_qs}\n{canonical_headers}\nhost\nUNSIGNED-PAYLOAD"
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            ]
        )
        signature = hmac.new(
            self._signing_key(date_stamp),
            string_to_sign.encode(),
            hashlib.sha256,
        ).hexdigest()
        url = f"{scheme}://{host}{canonical_uri}?{canonical_qs}&X-Amz-Signature={signature}"
        expires_at_ms = int((dt + datetime.timedelta(seconds=expires_sec)).timestamp() * 1000)
        return url, expires_at_ms

    def create_multipart_upload(
        self,
        team_id: str,
        object_key: str,
        *,
        mime: str,
        size: int,
        expected_sha256: str,
        part_size: int = DEFAULT_PART_SIZE,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
        upload_id: str = "",
        now_dt: datetime.datetime | None = None,
    ) -> UploadSession:
        _validate_tenant_key(team_id, object_key)
        require(isinstance(size, int) and size > 0 and part_size > 0, "上传大小或分片大小无效。", 400)
        require(isinstance(mime, str) and bool(mime.strip()) and len(mime) <= 128, "MIME 类型无效。", 400)
        expected = _validate_sha256(expected_sha256)
        part_count = (size + part_size - 1) // part_size
        if part_count == 1:
            tracking_id = upload_id or ("single_" + uid())
            url, expires_at = self.presign_url("PUT", object_key, expires_in_ms=expires_in_ms, now_dt=now_dt)
            urls = {1: url}
        else:
            tracking_id = upload_id or self.initiate_multipart_upload(object_key, mime=mime.strip(), now_dt=now_dt)
            urls = {}
            expires_at = now() + max(1_000, expires_in_ms)
            for part_no in range(1, part_count + 1):
                url, expires_at = self.presign_url(
                    "PUT",
                    object_key,
                    expires_in_ms=expires_in_ms,
                    query_params={"partNumber": str(part_no), "uploadId": tracking_id},
                    now_dt=now_dt,
                )
                urls[part_no] = url
        return UploadSession(
            upload_id=tracking_id,
            team_id=team_id,
            object_key=object_key,
            part_size=part_size,
            upload_urls=urls,
            expires_at=expires_at,
            backend=self.backend,
            expected_sha256=expected,
            expected_size=size,
            mime=mime.strip(),
        )

    def build_upload_session(
        self,
        req: UploadRequest,
        *,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
        now_dt: datetime.datetime | None = None,
    ) -> UploadSession:
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", req.filename).strip("._") or "blob"
        object_key = _validate_tenant_key(req.team_id, f"{req.team_id}/{req.room_id}/{uid()}_{safe_name}")
        return self.create_multipart_upload(
            req.team_id,
            object_key,
            mime=req.mime,
            size=req.size,
            expected_sha256=req.expected_sha256,
            part_size=req.part_size,
            expires_in_ms=expires_in_ms,
            now_dt=now_dt,
        )

    def issue_download_url(
        self,
        team_id: str,
        object_key: str,
        *,
        file_id: str,
        permission_version: int,
        actor_id: str = "",
        sha256: str = "",
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
        now_dt: datetime.datetime | None = None,
    ) -> DownloadGrant:
        _validate_tenant_key(team_id, object_key)
        url, expires_at = self.presign_url("GET", object_key, expires_in_ms=expires_in_ms, now_dt=now_dt)
        grant_sig = hmac.new(
            self._access_key_secret.encode(),
            f"GRANT:{self.backend}:{team_id}:{object_key}:{file_id}:{actor_id}:{permission_version}:{expires_at}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return DownloadGrant(
            file_id=file_id,
            team_id=team_id,
            object_key=object_key,
            url=url,
            expires_at=expires_at,
            sha256=_validate_sha256(sha256) if sha256 else "",
            permission_version=permission_version,
            actor_id=actor_id,
            signature=grant_sig,
        )

    def verify_download_grant(
        self,
        grant: DownloadGrant,
        *,
        current_permission_version: int,
        now_ms: int | None = None,
    ) -> bool:
        current = now() if now_ms is None else now_ms
        if current > grant.expires_at or grant.permission_version < current_permission_version:
            return False
        expected = hmac.new(
            self._access_key_secret.encode(),
            f"GRANT:{self.backend}:{grant.team_id}:{grant.object_key}:{grant.file_id}:{grant.actor_id}:{grant.permission_version}:{grant.expires_at}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, grant.signature)

    def put_part(self, upload_id: str, part_number: int, data: bytes) -> PartItem:
        require(False, "S3/MinIO 客户端需直接通过预签名 URL 上传分片。", 409)
        raise AssertionError("unreachable")

    def complete_multipart_upload(self, upload_id: str, manifest: PartManifest) -> FileRecord:
        require(False, "请通过 TeamBackend/CloudAPI 完成分片清单校验与元数据提交。", 409)
        raise AssertionError("unreachable")

    def complete_remote_multipart_upload(
        self,
        object_key: str,
        upload_id: str,
        manifest: PartManifest,
        *,
        now_dt: datetime.datetime | None = None,
    ) -> None:
        body = build_complete_multipart_xml(manifest)
        url, headers = self.sign_headers(
            "POST",
            object_key,
            query_params={"uploadId": upload_id},
            headers={"Content-Type": "application/xml"},
            body=body,
            now_dt=now_dt,
        )
        status, _raw = self._request_fn("POST", url, headers, body, self._timeout)
        require(200 <= status < 300, f"S3/MinIO CompleteMultipartUpload 返回 HTTP {status}。", 502)

    def read_object(self, team_id: str, object_key: str) -> bytes:
        require(False, "远程对象存储需通过短期预签名 URL 读取对象。", 409)
        raise AssertionError("unreachable")

    def delete_object(self, team_id: str, object_key: str) -> bool:
        _validate_tenant_key(team_id, object_key)
        return False


class OSSV4ObjectStore:
    """Alibaba Cloud OSS V4 (OSS4-HMAC-SHA256) adapter with InitiateMultipartUpload support.

    Follows Alibaba Cloud OSS V4 authentication:
    - Virtual-host HTTPS URL: https://<bucket>.<endpoint-host>/<object-key>?...
    - Canonical URI includes /<bucket>/<object-key>
    - Signing key derivation: aliyun_v4<secret> -> date -> region -> oss -> aliyun_v4_request
    - Multipart uploads (size > part_size) call POST ?uploads to obtain a real OSS UploadId.
    - Long-term AccessKeySecret never leaves this server-side signer.
    """

    backend = "oss"

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key_id: str,
        access_key_secret: str,
        region: str = "cn-hangzhou",
        security_token: str = "",
        request_fn: HttpRequestFn | None = None,
        timeout: float = 15.0,
    ) -> None:
        parsed = urllib.parse.urlparse(endpoint)
        require(parsed.scheme == "https" and bool(parsed.hostname), "OSS 端点必须使用 HTTPS。", 400)
        require(bool(bucket) and bool(SAFE_ID_RE.fullmatch(bucket)), "OSS Bucket 名称无效。", 400)
        require(bool(region and region.strip()), "OSS Region 不能为空。", 400)
        require(bool(access_key_id) and bool(access_key_secret), "缺少服务端 OSS 凭据。", 400)
        self.endpoint = endpoint.rstrip("/")
        self.bucket = bucket
        self.region = region.strip()
        self._access_key_id = access_key_id
        self._access_key_secret = access_key_secret
        self._security_token = security_token
        self._request_fn: HttpRequestFn = request_fn or default_http_request
        self._timeout = timeout

    def __repr__(self) -> str:
        return f"OSSV4ObjectStore(backend='oss', bucket={self.bucket!r}, region={self.region!r})"

    def _signing_key(self, date_stamp: str) -> bytes:
        k_date = _hmac_sha256(("aliyun_v4" + self._access_key_secret).encode(), date_stamp)
        k_region = _hmac_sha256(k_date, self.region)
        k_product = _hmac_sha256(k_region, "oss")
        return _hmac_sha256(k_product, "aliyun_v4_request")

    def _resolve_target(self, object_key: str) -> tuple[str, str, str]:
        parsed = urllib.parse.urlparse(self.endpoint)
        host = parsed.netloc if parsed.netloc.startswith(self.bucket + ".") else f"{self.bucket}.{parsed.netloc}"
        clean_key = object_key.lstrip("/")
        encoded_key = _encode_uri_component(clean_key, safe="/-_.~")
        canonical_uri = f"/{_encode_uri_component(self.bucket)}/{encoded_key}"
        return host, encoded_key, canonical_uri

    def sign_headers(
        self,
        method: str,
        object_key: str,
        *,
        query_params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        now_dt: datetime.datetime | None = None,
    ) -> tuple[str, dict[str, str]]:
        method_upper = method.upper()
        dt = _utc_datetime(now_dt)
        oss_date = dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = dt.strftime("%Y%m%d")
        scope = f"{date_stamp}/{self.region}/oss/aliyun_v4_request"
        host, encoded_key, canonical_uri = self._resolve_target(object_key)

        header_map: dict[str, str] = {
            "host": host,
            "x-oss-content-sha256": "UNSIGNED-PAYLOAD",
            "x-oss-date": oss_date,
        }
        if self._security_token:
            header_map["x-oss-security-token"] = self._security_token
        for key, value in (headers or {}).items():
            header_map[key.lower()] = value.strip()

        sorted_keys = sorted(header_map)
        canonical_headers = "".join(f"{k}:{header_map[k]}\n" for k in sorted_keys)
        canonical_qs = _canonical_query(query_params or {}, omit_empty_equals=True)
        canonical_request = (
            f"{method_upper}\n{canonical_uri}\n{canonical_qs}\n{canonical_headers}\nhost\nUNSIGNED-PAYLOAD"
        )
        string_to_sign = "\n".join(
            [
                "OSS4-HMAC-SHA256",
                oss_date,
                scope,
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            ]
        )
        signature = hmac.new(self._signing_key(date_stamp), string_to_sign.encode(), hashlib.sha256).hexdigest()
        auth_header = (
            f"OSS4-HMAC-SHA256 Credential={self._access_key_id}/{scope},"
            f"AdditionalHeaders=host,Signature={signature}"
        )
        out_headers = {
            "Host": host,
            "x-oss-date": oss_date,
            "x-oss-content-sha256": "UNSIGNED-PAYLOAD",
            "Authorization": auth_header,
        }
        if self._security_token:
            out_headers["x-oss-security-token"] = self._security_token
        if "content-type" in header_map:
            out_headers["Content-Type"] = header_map["content-type"]
        qs_suffix = "?" + canonical_qs if canonical_qs else ""
        return f"https://{host}/{encoded_key}{qs_suffix}", out_headers

    def initiate_multipart_upload(
        self,
        object_key: str,
        *,
        mime: str = "application/octet-stream",
        now_dt: datetime.datetime | None = None,
    ) -> str:
        url, headers = self.sign_headers(
            "POST",
            object_key,
            query_params={"uploads": ""},
            headers={"Content-Type": mime},
            now_dt=now_dt,
        )
        status, raw = self._request_fn("POST", url, headers, b"", self._timeout)
        require(200 <= status < 300, f"OSS InitiateMultipartUpload 返回 HTTP {status}。", 502)
        return parse_upload_id_xml(raw)

    def presign_url(
        self,
        method: str,
        object_key: str,
        *,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
        query_params: dict[str, str] | None = None,
        now_dt: datetime.datetime | None = None,
    ) -> tuple[str, int]:
        method_upper = method.upper()
        require(method_upper in ("GET", "PUT", "HEAD", "DELETE"), "不支持的 OSS HTTP 方法。", 400)
        expires_sec = _clamp_expires_seconds(expires_in_ms)
        dt = _utc_datetime(now_dt)
        oss_date = dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = dt.strftime("%Y%m%d")
        scope = f"{date_stamp}/{self.region}/oss/aliyun_v4_request"
        host, encoded_key, canonical_uri = self._resolve_target(object_key)

        params: dict[str, str] = {
            "x-oss-signature-version": "OSS4-HMAC-SHA256",
            "x-oss-credential": f"{self._access_key_id}/{scope}",
            "x-oss-date": oss_date,
            "x-oss-expires": str(expires_sec),
            "x-oss-additional-headers": "host",
        }
        if self._security_token:
            params["x-oss-security-token"] = self._security_token
        if query_params:
            for key, value in query_params.items():
                params[str(key)] = str(value)

        canonical_qs = _canonical_query(params, omit_empty_equals=True)
        canonical_headers = f"host:{host}\n"
        canonical_request = (
            f"{method_upper}\n{canonical_uri}\n{canonical_qs}\n{canonical_headers}\nhost\nUNSIGNED-PAYLOAD"
        )
        string_to_sign = "\n".join(
            [
                "OSS4-HMAC-SHA256",
                oss_date,
                scope,
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            ]
        )
        signature = hmac.new(
            self._signing_key(date_stamp),
            string_to_sign.encode(),
            hashlib.sha256,
        ).hexdigest()
        url = f"https://{host}/{encoded_key}?{canonical_qs}&x-oss-signature={signature}"
        expires_at_ms = int((dt + datetime.timedelta(seconds=expires_sec)).timestamp() * 1000)
        return url, expires_at_ms

    def create_multipart_upload(
        self,
        team_id: str,
        object_key: str,
        *,
        mime: str,
        size: int,
        expected_sha256: str,
        part_size: int = DEFAULT_PART_SIZE,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
        upload_id: str = "",
        now_dt: datetime.datetime | None = None,
    ) -> UploadSession:
        _validate_tenant_key(team_id, object_key)
        require(isinstance(size, int) and size > 0 and part_size > 0, "上传大小或分片大小无效。", 400)
        require(isinstance(mime, str) and bool(mime.strip()) and len(mime) <= 128, "MIME 类型无效。", 400)
        expected = _validate_sha256(expected_sha256)
        part_count = (size + part_size - 1) // part_size
        if part_count == 1:
            tracking_id = upload_id or ("single_" + uid())
            url, expires_at = self.presign_url("PUT", object_key, expires_in_ms=expires_in_ms, now_dt=now_dt)
            urls = {1: url}
        else:
            tracking_id = upload_id or self.initiate_multipart_upload(object_key, mime=mime.strip(), now_dt=now_dt)
            urls = {}
            expires_at = now() + max(1_000, expires_in_ms)
            for part_no in range(1, part_count + 1):
                url, expires_at = self.presign_url(
                    "PUT",
                    object_key,
                    expires_in_ms=expires_in_ms,
                    query_params={"partNumber": str(part_no), "uploadId": tracking_id},
                    now_dt=now_dt,
                )
                urls[part_no] = url
        return UploadSession(
            upload_id=tracking_id,
            team_id=team_id,
            object_key=object_key,
            part_size=part_size,
            upload_urls=urls,
            expires_at=expires_at,
            backend=self.backend,
            expected_sha256=expected,
            expected_size=size,
            mime=mime.strip(),
        )

    def build_upload_session(
        self,
        req: UploadRequest,
        *,
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
        now_dt: datetime.datetime | None = None,
    ) -> UploadSession:
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", req.filename).strip("._") or "blob"
        object_key = _validate_tenant_key(req.team_id, f"{req.team_id}/{req.room_id}/{uid()}_{safe_name}")
        return self.create_multipart_upload(
            req.team_id,
            object_key,
            mime=req.mime,
            size=req.size,
            expected_sha256=req.expected_sha256,
            part_size=req.part_size,
            expires_in_ms=expires_in_ms,
            now_dt=now_dt,
        )

    def issue_download_url(
        self,
        team_id: str,
        object_key: str,
        *,
        file_id: str,
        permission_version: int,
        actor_id: str = "",
        sha256: str = "",
        expires_in_ms: int = DEFAULT_SIGNED_TTL_MS,
        now_dt: datetime.datetime | None = None,
    ) -> DownloadGrant:
        _validate_tenant_key(team_id, object_key)
        url, expires_at = self.presign_url("GET", object_key, expires_in_ms=expires_in_ms, now_dt=now_dt)
        grant_sig = hmac.new(
            self._access_key_secret.encode(),
            f"GRANT:{self.backend}:{team_id}:{object_key}:{file_id}:{actor_id}:{permission_version}:{expires_at}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return DownloadGrant(
            file_id=file_id,
            team_id=team_id,
            object_key=object_key,
            url=url,
            expires_at=expires_at,
            sha256=_validate_sha256(sha256) if sha256 else "",
            permission_version=permission_version,
            actor_id=actor_id,
            signature=grant_sig,
        )

    def verify_download_grant(
        self,
        grant: DownloadGrant,
        *,
        current_permission_version: int,
        now_ms: int | None = None,
    ) -> bool:
        current = now() if now_ms is None else now_ms
        if current > grant.expires_at or grant.permission_version < current_permission_version:
            return False
        expected = hmac.new(
            self._access_key_secret.encode(),
            f"GRANT:{self.backend}:{grant.team_id}:{grant.object_key}:{grant.file_id}:{grant.actor_id}:{grant.permission_version}:{grant.expires_at}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, grant.signature)

    def put_part(self, upload_id: str, part_number: int, data: bytes) -> PartItem:
        require(False, "OSS 客户端需直接通过预签名 URL 上传分片。", 409)
        raise AssertionError("unreachable")

    def complete_multipart_upload(self, upload_id: str, manifest: PartManifest) -> FileRecord:
        require(False, "请通过 TeamBackend/CloudAPI 完成分片清单校验与元数据提交。", 409)
        raise AssertionError("unreachable")

    def complete_remote_multipart_upload(
        self,
        object_key: str,
        upload_id: str,
        manifest: PartManifest,
        *,
        now_dt: datetime.datetime | None = None,
    ) -> None:
        body = build_complete_multipart_xml(manifest)
        url, headers = self.sign_headers(
            "POST",
            object_key,
            query_params={"uploadId": upload_id},
            headers={"Content-Type": "application/xml"},
            now_dt=now_dt,
        )
        status, _raw = self._request_fn("POST", url, headers, body, self._timeout)
        require(200 <= status < 300, f"OSS CompleteMultipartUpload 返回 HTTP {status}。", 502)

    def read_object(self, team_id: str, object_key: str) -> bytes:
        require(False, "远程对象存储需通过短期预签名 URL 读取对象。", 409)
        raise AssertionError("unreachable")

    def delete_object(self, team_id: str, object_key: str) -> bool:
        _validate_tenant_key(team_id, object_key)
        return False


def build_remote_object_store(
    *,
    backend: str,
    endpoint: str,
    bucket: str,
    access_key_id: str,
    access_key_secret: str,
    region: str = "cn-hangzhou",
    public_endpoint: str = "",
    security_token: str = "",
    request_fn: HttpRequestFn | None = None,
) -> S3V4ObjectStore | OSSV4ObjectStore:
    require(backend in ("minio", "oss"), "仅支持 minio 或 oss 对象存储配置。", 400)
    if backend == "oss":
        return OSSV4ObjectStore(
            endpoint=endpoint,
            bucket=bucket,
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
            region=region,
            security_token=security_token,
            request_fn=request_fn,
        )
    return S3V4ObjectStore(
        endpoint=endpoint,
        bucket=bucket,
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
        region=region,
        public_endpoint=public_endpoint,
        request_fn=request_fn,
    )


def summarize_presign_target(store: S3V4ObjectStore | OSSV4ObjectStore) -> dict[str, Any]:
    return {
        "backend": store.backend,
        "bucket": store.bucket,
        "region": store.region,
        "signature_scheme": "OSS4-HMAC-SHA256" if store.backend == "oss" else "AWS4-HMAC-SHA256",
        "key_id_hash": digest(store._access_key_id)[:12],
    }
