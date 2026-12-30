CREATE TABLE IF NOT EXISTS users(
    id TEXT PRIMARY KEY, login TEXT UNIQUE COLLATE NOCASE, salt TEXT NOT NULL, password TEXT NOT NULL,
    name TEXT NOT NULL, bot TEXT NOT NULL UNIQUE, role TEXT NOT NULL, mode TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
    id TEXT PRIMARY KEY, user TEXT NOT NULL REFERENCES users(id), expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS teams(id TEXT PRIMARY KEY, name TEXT, owner TEXT REFERENCES users(id), created INTEGER);
CREATE TABLE IF NOT EXISTS members(
    team TEXT REFERENCES teams(id), user TEXT REFERENCES users(id), joined INTEGER,
    PRIMARY KEY(team,user)
);
CREATE TABLE IF NOT EXISTS rooms(
    id TEXT PRIMARY KEY, team TEXT REFERENCES teams(id), name TEXT, goal TEXT, owner TEXT REFERENCES users(id),
    recording TEXT DEFAULT 'manual', keep INTEGER DEFAULT 30, created INTEGER
);
CREATE TABLE IF NOT EXISTS seats(
    room TEXT REFERENCES rooms(id), user TEXT REFERENCES users(id), joined INTEGER,
    PRIMARY KEY(room,user)
);
CREATE TABLE IF NOT EXISTS invites(
    hash TEXT PRIMARY KEY, team TEXT REFERENCES teams(id), rooms TEXT, owner TEXT, expires INTEGER, used TEXT
);
CREATE TABLE IF NOT EXISTS topics(
    id TEXT PRIMARY KEY, team TEXT REFERENCES teams(id), title TEXT, products TEXT, repos TEXT,
    parent TEXT, owner TEXT, created INTEGER, changed INTEGER
);
CREATE TABLE IF NOT EXISTS links(room TEXT REFERENCES rooms(id), topic TEXT REFERENCES topics(id), PRIMARY KEY(room,topic));
CREATE TABLE IF NOT EXISTS posts(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, room TEXT REFERENCES rooms(id),
    topic TEXT REFERENCES topics(id), author TEXT REFERENCES users(id), bot TEXT, kind TEXT, body TEXT,
    meta TEXT, reply TEXT, created INTEGER, removed INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS by_room ON posts(room,seq);
CREATE INDEX IF NOT EXISTS by_topic ON posts(topic,seq);
CREATE TABLE IF NOT EXISTS asks(
    id TEXT PRIMARY KEY, post TEXT REFERENCES posts(id), room TEXT REFERENCES rooms(id),
    owner TEXT REFERENCES users(id), sender TEXT REFERENCES users(id), kind TEXT, state TEXT,
    version INTEGER, updated INTEGER, lease TEXT, until INTEGER, result TEXT,
    UNIQUE(post,owner)
);
CREATE TABLE IF NOT EXISTS work_progress(
    ask TEXT PRIMARY KEY REFERENCES asks(id) ON DELETE CASCADE,
    job TEXT, parts TEXT, updated INTEGER
);
CREATE TABLE IF NOT EXISTS uploads(
    id TEXT PRIMARY KEY, owner TEXT, room TEXT, name TEXT, size INTEGER, created INTEGER, post TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS chunks(
    file TEXT REFERENCES uploads(id) ON DELETE CASCADE, idx INTEGER, bytes BLOB,
    PRIMARY KEY(file,idx)
);
CREATE TABLE IF NOT EXISTS bugs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, team TEXT, title TEXT, product TEXT, state TEXT,
    owner TEXT, version TEXT, fix TEXT, author TEXT, updated INTEGER, detail TEXT
);
CREATE TABLE IF NOT EXISTS evidence(
    post TEXT PRIMARY KEY REFERENCES posts(id), bug INTEGER REFERENCES bugs(id), room TEXT REFERENCES rooms(id),
    result TEXT, note TEXT, reported TEXT
);
CREATE INDEX IF NOT EXISTS evidence_by_bug ON evidence(bug,room);
CREATE TABLE IF NOT EXISTS meetings(
    id TEXT PRIMARY KEY, room TEXT, topic TEXT, host TEXT, recorder TEXT, epoch INTEGER,
    state TEXT, started INTEGER, ended INTEGER, expires INTEGER, report TEXT, heartbeat INTEGER,
    source TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS recording ON meetings(room) WHERE ended=0;
CREATE TABLE IF NOT EXISTS segments(
    id TEXT PRIMARY KEY, meeting TEXT REFERENCES meetings(id) ON DELETE CASCADE,
    speaker TEXT, body TEXT, raw TEXT, offset INTEGER, duration INTEGER, wave BLOB, author TEXT, changed INTEGER,
    engine TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS by_meeting ON segments(meeting,offset);
CREATE TABLE IF NOT EXISTS live_minutes(
    meeting TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
    body TEXT NOT NULL, updated INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS receipts(
    user TEXT, request TEXT, action TEXT, hash TEXT, response TEXT, created INTEGER,
    PRIMARY KEY(user,request)
);
CREATE TABLE IF NOT EXISTS clock(id INTEGER PRIMARY KEY, revision INTEGER);
INSERT OR IGNORE INTO clock VALUES(1,0);
CREATE TABLE IF NOT EXISTS resources(
    id TEXT PRIMARY KEY, team TEXT, kind TEXT, name TEXT COLLATE NOCASE,
    UNIQUE(team,kind,name)
);
CREATE TABLE IF NOT EXISTS subscriptions(
    room TEXT REFERENCES rooms(id), product TEXT, topic TEXT, PRIMARY KEY(room,product)
);
CREATE TABLE IF NOT EXISTS seen(room TEXT, user TEXT, seq INTEGER, PRIMARY KEY(room,user));
CREATE TABLE IF NOT EXISTS permissions(room TEXT, user TEXT, policy TEXT, PRIMARY KEY(room,user));
