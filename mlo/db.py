"""Banco SQLite: conexão e migrações versionadas."""
import sqlite3
from pathlib import Path

MIGRATIONS = [
    """
    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        roots TEXT NOT NULL,
        total INTEGER NOT NULL DEFAULT 0,
        done INTEGER NOT NULL DEFAULT 0,
        errors INTEGER NOT NULL DEFAULT 0,
        message TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE files (
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL UNIQUE,
        size INTEGER,
        mtime REAL,
        ext TEXT,
        duration REAL,
        error TEXT,
        scanned_at TEXT,
        job_id INTEGER REFERENCES jobs(id)
    );
    CREATE INDEX idx_files_job ON files(job_id);
    CREATE TABLE tags_original (
        file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
        title TEXT, artist TEXT, album TEXT, albumartist TEXT,
        date TEXT, tracknumber TEXT, discnumber TEXT, genre TEXT
    );
    """,
    """
    ALTER TABLE jobs ADD COLUMN params TEXT;
    CREATE TABLE proposals (
        file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
        title TEXT, artist TEXT, album TEXT, albumartist TEXT,
        date TEXT, tracknumber TEXT, discnumber TEXT, genre TEXT,
        issues TEXT NOT NULL DEFAULT '[]',
        confidence INTEGER NOT NULL DEFAULT 100,
        dup_of INTEGER,
        source TEXT NOT NULL DEFAULT 'local',
        edited INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE operations (
        id INTEGER PRIMARY KEY,
        job_id INTEGER NOT NULL REFERENCES jobs(id),
        file_id INTEGER,
        src TEXT NOT NULL,
        dst TEXT NOT NULL,
        mode TEXT NOT NULL,
        write_tags INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        error TEXT
    );
    CREATE INDEX idx_ops_job ON operations(job_id);
    """,
    # capa do álbum (link da imagem em alta, vinda do Deezer/iTunes/Cover Art Archive)
    "ALTER TABLE proposals ADD COLUMN cover TEXT;",
    # v1.1: dados técnicos e qualidade, tags extras, letras e álbuns identificados
    """
    ALTER TABLE files ADD COLUMN bitrate INTEGER;
    ALTER TABLE files ADD COLUMN samplerate INTEGER;
    ALTER TABLE files ADD COLUMN bits INTEGER;
    ALTER TABLE files ADD COLUMN channels INTEGER;
    ALTER TABLE files ADD COLUMN quality TEXT;
    ALTER TABLE files ADD COLUMN cutoff INTEGER;
    """ + "".join(f"ALTER TABLE tags_original ADD COLUMN {k} TEXT; ALTER TABLE proposals ADD COLUMN {k} TEXT;"
                  for k in ("tracktotal", "disctotal", "isrc", "label", "releasetype", "barcode", "composer")) + """
    ALTER TABLE proposals ADD COLUMN lyrics TEXT;
    CREATE TABLE albums (
        id INTEGER PRIMARY KEY,
        job_id INTEGER NOT NULL,
        akey TEXT NOT NULL,
        source TEXT, ext_id TEXT, title TEXT, artist TEXT, date TEXT, cover TEXT, link TEXT,
        nb_tracks INTEGER, matched INTEGER, local INTEGER,
        missing TEXT NOT NULL DEFAULT '[]',
        UNIQUE(job_id, akey)
    );
    """,
    # tags completas de antes de gravar (o Desfazer devolve tudo, inclusive listas com vários valores)
    "ALTER TABLE operations ADD COLUMN backup TEXT;",
    # v1.1.1: tempo trabalhado, resultado da última pesquisa online e álbum identificado (para reanalisar)
    """
    ALTER TABLE jobs ADD COLUMN elapsed REAL NOT NULL DEFAULT 0;
    ALTER TABLE proposals ADD COLUMN online_status TEXT;
    ALTER TABLE proposals ADD COLUMN online_job INTEGER;
    ALTER TABLE proposals ADD COLUMN album_fix TEXT;
    """,
    # v1.1.2: impressão digital do som (vazio = não deu para ler)
    "ALTER TABLE files ADD COLUMN sound BLOB;",
    # v1.1.3: 'notfound' = a letra já foi procurada e não existe (a busca automática não repete)
    "ALTER TABLE proposals ADD COLUMN lyrics_status TEXT;",
    # v1.2: IDs do MusicBrainz/AcoustID gravados nas músicas (pesquisa direta pelo ID, como o Picard)
    "".join(f"ALTER TABLE tags_original ADD COLUMN {k} TEXT; ALTER TABLE proposals ADD COLUMN {k} TEXT;"
            for k in ("mb_recording", "mb_release", "mb_releasegroup", "mb_artist", "acoustid")),
    # 1 = os IDs acima já foram lidos deste arquivo (os analisados antes da v1.2 são lidos uma vez)
    "ALTER TABLE files ADD COLUMN mbids_read INTEGER NOT NULL DEFAULT 0;",
    # v1.2: rodadas da organização automática da pasta vigiada (modo servidor)
    """
    CREATE TABLE auto_runs(id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, scan_job INTEGER,
                           organize_job INTEGER, review_job INTEGER, found INTEGER, moved INTEGER, review INTEGER,
                           message TEXT);
    """,
    # v1.2.0.1: marcas presas ao caminho do arquivo (sobrevivem a novas análises): hold = 'review' | 'skip';
    # gone = 'discard' | 'trash' | 'deleted' (gone_job = tarefa de mover, para desfazer); fresh = limpar e buscar de novo
    """
    ALTER TABLE files ADD COLUMN hold TEXT;
    ALTER TABLE files ADD COLUMN hold_note TEXT;
    ALTER TABLE files ADD COLUMN gone TEXT;
    ALTER TABLE files ADD COLUMN gone_job INTEGER;
    ALTER TABLE files ADD COLUMN fresh INTEGER NOT NULL DEFAULT 0;
    """,
    # v1.2.0.10: M4A/OGG/Opus normais de ~128 kbps deixaram de ser "Qualidade baixa": confere de novo
    """
    UPDATE files SET quality=NULL WHERE lower(ext) IN ('.m4a','.aac','.ogg','.opus') AND bitrate >= 112
           AND quality LIKE '%Qualidade baixa%';
    """,
    # v1.2.0.10: varredura da biblioteca. checked = varredura em que a música apareceu (vazio = nova);
    # check_kept = o que o usuário mandou deixar como está
    """
    ALTER TABLE files ADD COLUMN checked INTEGER;
    CREATE TABLE library_checks(id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, mode TEXT, status TEXT,
                                step TEXT, tries INTEGER NOT NULL DEFAULT 0, scan_job INTEGER, fill_job INTEGER,
                                organize_job INTEGER, message TEXT, report TEXT);
    CREATE TABLE check_kept(path TEXT, kind TEXT, PRIMARY KEY(path, kind));
    """,
    # começos da etapa sem ela terminar nem falhar: o app caiu no meio (memória); 3 vezes = para
    "ALTER TABLE library_checks ADD COLUMN starts INTEGER NOT NULL DEFAULT 0;",
]


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        conn.executescript(f"BEGIN; {sql} PRAGMA user_version={i}; COMMIT;")
