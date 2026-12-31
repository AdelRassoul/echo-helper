import os
import sqlite3
from pathlib import Path
from datetime import datetime

HOME_DIR = Path.home()
# ECHO_DATA_DIR lets the tests use a throwaway folder instead of your real data.
ECHO_DIR = Path(os.environ.get("ECHO_DATA_DIR") or HOME_DIR / "Echo")
DB_PATH = ECHO_DIR / "echo_local.db"

def get_db_connection():
    ECHO_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn

def backup_database(conn, version):
    """Dated copy through SQLite's own backup API, which includes the WAL."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = ECHO_DIR / f"echo_local.v{version}.{stamp}.bak.db"
    target = sqlite3.connect(str(path))
    try:
        conn.backup(target)
    finally:
        target.close()
    print(f"✅ Database backed up to: {path}")

def get_current_schema_version(conn):
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT version FROM schema_version ORDER BY version DESC LIMIT 1")
        row = cursor.fetchone()
        return row['version'] if row else 0
    except sqlite3.OperationalError:
        return 0

LATEST_VERSION = 7

def run_migrations():
    conn = get_db_connection()
    current_version = get_current_schema_version(conn)
    
    print(f"📊 Current schema version: {current_version}")

    if 0 < current_version < LATEST_VERSION:
        backup_database(conn, current_version)
    
    if current_version < 1:
        print("🔄 Running migration 1: Initial schema setup...")
        cursor = conn.cursor()
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                applied_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
            )
        """)
        
        schema_sql = """
        CREATE TABLE IF NOT EXISTS GENRE_TYPE (
            type_id INTEGER PRIMARY KEY,
            name_en TEXT UNIQUE,
            name_ar TEXT
        );
        CREATE TABLE IF NOT EXISTS GENRE (
            genre_id INTEGER PRIMARY KEY,
            name_en TEXT UNIQUE,
            name_ar TEXT,
            type_id INTEGER REFERENCES GENRE_TYPE(type_id)
        );
        CREATE TABLE IF NOT EXISTS BOOK (
            book_id INTEGER PRIMARY KEY,
            external_id TEXT UNIQUE,
            title TEXT,
            source_system TEXT,
            split TEXT,
            gold_genre_id INTEGER REFERENCES GENRE(genre_id),
            n_words INTEGER,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS CHUNK (
            chunk_id INTEGER PRIMARY KEY,
            book_id INTEGER REFERENCES BOOK(book_id),
            chunk_index INTEGER,
            text TEXT,
            n_words INTEGER
        );
        CREATE TABLE IF NOT EXISTS MODEL (
            model_id INTEGER PRIMARY KEY,
            name TEXT UNIQUE,
            version_tag TEXT,
            local_path TEXT,
            is_production INTEGER,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS INFERENCE_RUN (
            run_id INTEGER PRIMARY KEY,
            model_id REFERENCES MODEL(model_id),
            book_id REFERENCES BOOK(book_id),
            input_kind TEXT,
            n_chunks INTEGER,
            winner_genre_id REFERENCES GENRE(genre_id),
            confidence REAL,
            unanimous INTEGER,
            top3_json TEXT,
            elapsed_ms INTEGER,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS CHUNK_PREDICTION (
            chunk_pred_id INTEGER PRIMARY KEY,
            run_id REFERENCES INFERENCE_RUN(run_id),
            chunk_id REFERENCES CHUNK(chunk_id),
            predicted_genre_id REFERENCES GENRE(genre_id),
            confidence REAL
        );
        CREATE TABLE IF NOT EXISTS EVALUATION (
            eval_id INTEGER PRIMARY KEY,
            model_id REFERENCES MODEL(model_id),
            dataset_tag TEXT,
            split TEXT,
            n_docs INTEGER,
            accuracy REAL,
            f1_macro REAL,
            evaluated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS type_allowed_genre (
            type_id INTEGER NOT NULL REFERENCES GENRE_TYPE(type_id),
            genre_id INTEGER NOT NULL REFERENCES GENRE(genre_id),
            PRIMARY KEY (type_id, genre_id)
        );
        CREATE TABLE IF NOT EXISTS app_user (
            user_id INTEGER PRIMARY KEY AUTOINCREMENT,
            cloud_user_id INTEGER UNIQUE,
            username TEXT UNIQUE NOT NULL,
            display_name TEXT NOT NULL,
            classifier_mode TEXT NOT NULL DEFAULT 'local' CHECK (classifier_mode IN ('local','cloud')),
            lease_token_hash TEXT,
            lease_expires_at TEXT,
            last_login_at TEXT,
            created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        CREATE TABLE IF NOT EXISTS project (
            project_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
            title TEXT NOT NULL CHECK (length(trim(title)) > 0),
            quote TEXT,
            created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            last_opened_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_project_user ON project(user_id, updated_at);
        CREATE TABLE IF NOT EXISTS node (
            node_id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
            parent_id INTEGER REFERENCES node(node_id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('folder','txt','md','link','pdf','png')),
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            position INTEGER DEFAULT 0,
            content TEXT,
            url TEXT,
            file_path TEXT,
            created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (project_id, parent_id, name),
            CHECK (
                (kind = 'folder' AND content IS NULL AND url IS NULL AND file_path IS NULL) OR
                (kind IN ('txt','md') AND content IS NOT NULL AND url IS NULL AND file_path IS NULL) OR
                (kind = 'link' AND url IS NOT NULL AND content IS NULL AND file_path IS NULL) OR
                (kind IN ('pdf','png') AND content IS NULL AND url IS NULL)
            )
        );
        CREATE INDEX IF NOT EXISTS idx_node_project ON node(project_id);
        CREATE INDEX IF NOT EXISTS idx_node_parent ON node(parent_id, position);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_node_root_name ON node(project_id, name) WHERE parent_id IS NULL;
        CREATE TABLE IF NOT EXISTS snapshot (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_id INTEGER NOT NULL REFERENCES node(node_id) ON DELETE CASCADE,
            label TEXT,
            content TEXT NOT NULL,
            origin TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('manual','auto_before_ai','auto_before_restore')),
            created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        CREATE INDEX IF NOT EXISTS idx_snapshot_node ON snapshot(node_id, created_at);
        CREATE TABLE IF NOT EXISTS open_tab (
            tab_id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL REFERENCES project(project_id) ON DELETE CASCADE,
            node_id INTEGER NOT NULL REFERENCES node(node_id) ON DELETE CASCADE,
            tab_order INTEGER DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0,1)),
            UNIQUE (project_id, node_id)
        );
        CREATE INDEX IF NOT EXISTS idx_open_tab_project ON open_tab(project_id, tab_order);
        CREATE INDEX IF NOT EXISTS idx_open_tab_node ON open_tab(node_id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_open_tab_one_active ON open_tab(project_id) WHERE is_active = 1;
        CREATE TABLE IF NOT EXISTS library_book (
            lib_book_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            author TEXT,
            file_path TEXT NOT NULL,
            source_note TEXT,
            added_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        );
        CREATE INDEX IF NOT EXISTS idx_library_book_user ON library_book(user_id);
        CREATE TABLE IF NOT EXISTS library_chunk (
            lib_chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
            lib_book_id INTEGER NOT NULL REFERENCES library_book(lib_book_id) ON DELETE CASCADE,
            chapter TEXT,
            position INTEGER NOT NULL,
            n_words INTEGER,
            vector_ref TEXT,
            UNIQUE (lib_book_id, position)
        );
        CREATE INDEX IF NOT EXISTS idx_library_chunk_book ON library_chunk(lib_book_id);
        CREATE TABLE IF NOT EXISTS paragraph_label (
            label_id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_id INTEGER NOT NULL REFERENCES node(node_id) ON DELETE CASCADE,
            para_index INTEGER NOT NULL,
            para_hash TEXT,
            type_id INTEGER REFERENCES GENRE_TYPE(type_id),
            rule_label TEXT,
            confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
            certainty TEXT CHECK (certainty IN ('confident','likely','uncertain')),
            model_id INTEGER REFERENCES MODEL(model_id),
            created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (node_id, para_index),
            CHECK ((type_id IS NOT NULL AND rule_label IS NULL) OR (type_id IS NULL AND rule_label IS NOT NULL))
        );
        CREATE INDEX IF NOT EXISTS idx_pl_node ON paragraph_label(node_id);
        CREATE INDEX IF NOT EXISTS idx_pl_type ON paragraph_label(type_id);
        CREATE INDEX IF NOT EXISTS idx_pl_model ON paragraph_label(model_id);
        CREATE TABLE IF NOT EXISTS paragraph_label_genre (
            label_id INTEGER NOT NULL REFERENCES paragraph_label(label_id) ON DELETE CASCADE,
            genre_id INTEGER NOT NULL REFERENCES GENRE(genre_id),
            score REAL CHECK (score IS NULL OR (score >= 0 AND score <= 1)),
            certainty TEXT CHECK (certainty IN ('ok','possible')),
            PRIMARY KEY (label_id, genre_id)
        );
        CREATE INDEX IF NOT EXISTS idx_plg_genre ON paragraph_label_genre(genre_id);
        CREATE TABLE IF NOT EXISTS suggestion (
            suggestion_id INTEGER PRIMARY KEY AUTOINCREMENT,
            node_id INTEGER NOT NULL REFERENCES node(node_id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK (kind IN ('self_echo','recommendation','web_snippet','alternative_phrasing','continue','inspire')),
            body TEXT NOT NULL,
            is_generated INTEGER NOT NULL CHECK (is_generated IN (0,1)),
            source_title TEXT,
            source_author TEXT,
            source_chapter TEXT,
            source_url TEXT,
            lib_book_id INTEGER REFERENCES library_book(lib_book_id) ON DELETE SET NULL,
            similarity REAL CHECK (similarity IS NULL OR (similarity >= 0 AND similarity <= 1)),
            outcome TEXT NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending','accepted','edited','dismissed','regenerated')),
            snapshot_id INTEGER REFERENCES snapshot(snapshot_id) ON DELETE SET NULL,
            created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            CHECK (is_generated = 1 OR source_title IS NOT NULL)
        );
        CREATE INDEX IF NOT EXISTS idx_suggestion_node ON suggestion(node_id);
        CREATE INDEX IF NOT EXISTS idx_suggestion_lib_book ON suggestion(lib_book_id);
        CREATE INDEX IF NOT EXISTS idx_suggestion_snapshot ON suggestion(snapshot_id);
        CREATE TABLE IF NOT EXISTS web_snippet_cache (
            cache_id INTEGER PRIMARY KEY AUTOINCREMENT,
            query_text TEXT NOT NULL,
            snippet TEXT NOT NULL,
            source_title TEXT,
            source_author TEXT,
            source_url TEXT,
            fetched_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (query_text, source_url)
        );
        
        CREATE TRIGGER IF NOT EXISTS trg_node_touch_update
        AFTER UPDATE OF name, content, url, file_path, parent_id, position ON node
        FOR EACH ROW
        BEGIN
            UPDATE node SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE node_id = NEW.node_id;
            UPDATE project SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE project_id = NEW.project_id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_node_touch_insert
        AFTER INSERT ON node
        FOR EACH ROW
        BEGIN
            UPDATE project SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE project_id = NEW.project_id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_node_no_self_parent
        BEFORE UPDATE ON node
        FOR EACH ROW
        WHEN NEW.parent_id IS NOT NULL AND NEW.parent_id = NEW.node_id
        BEGIN
            SELECT RAISE(ABORT, 'A node cannot be its own parent');
        END;

        CREATE TRIGGER IF NOT EXISTS trg_plg_max_3_genres
        BEFORE INSERT ON paragraph_label_genre
        FOR EACH ROW
        WHEN (SELECT COUNT(*) FROM paragraph_label_genre WHERE label_id = NEW.label_id) >= 3
        BEGIN
            SELECT RAISE(ABORT, 'Maximum 3 genres per paragraph label');
        END;
        """
        
        seed_sql = """
        INSERT OR IGNORE INTO GENRE_TYPE (type_id, name_ar, name_en) VALUES
        (1,'رواية','Novel'), (2,'سيناريو ومسرح','Script and theatre'), (3,'شعر','Poetry'),
        (4,'مقال','Essay'), (5,'خبر صحفي','News report'), (6,'مدونة','Blog'),
        (7,'سيرة ومذكرات','Biography and memoir'), (8,'نص ديني','Religious text');

        INSERT OR IGNORE INTO GENRE (genre_id, name_ar, name_en) VALUES
        (1,'أدبي','Literary'), (2,'أطفال','Children'), (3,'أكاديمي','Academic'),
        (4,'اجتماعي','Social'), (5,'اقتصادي','Economic'), (6,'تاريخي','Historical'),
        (7,'ثقافي','Cultural'), (8,'جريمة','Crime'), (9,'خيال علمي','Science fiction'),
        (10,'دراما','Drama'), (11,'ديني','Religious'), (12,'رعب','Horror'),
        (13,'رومانسية','Romance'), (14,'سياسي','Political'), (15,'شخصي','Personal'),
        (16,'فانتازيا','Fantasy'), (17,'فلسفية','Philosophical'), (18,'كوميديا','Comedy'),
        (19,'مغامرة','Adventure'), (20,'واقعية','Realistic');

        INSERT OR IGNORE INTO type_allowed_genre (type_id, genre_id) VALUES
        (1,16),(1,9),(1,13),(1,12),(1,8),(1,19),(1,6),(1,10),(1,18),(1,17),(1,20),(1,2),
        (2,10),(2,18),(2,12),(2,8),(2,9),(2,16),(2,13),(2,19),(2,6),
        (4,14),(4,4),(4,5),(4,7),(4,17),(4,6),(4,3),
        (5,14),(5,5),(5,7),(5,4),
        (6,15),(6,6),
        (7,6),(7,14),(7,1),(7,3),
        (8,11);
        """
        
        try:
            cursor.executescript(schema_sql)
            cursor.executescript(seed_sql)
            cursor.execute("INSERT INTO schema_version (version) VALUES (1)")
            conn.commit()
            print("✅ Migration 1 completed successfully")
        except Exception as e:
            print(f"❌ Migration 1 failed: {e}")
            conn.rollback()
            raise
    
    # Migration 2: Revert cloud_user_id from TEXT to INTEGER
    if current_version < 2:
        print("🔄 Running migration 2: Revert cloud_user_id to INTEGER...")
        cursor = conn.cursor()

        # Must be OFF before the rebuild: with it ON, DROP TABLE app_user
        # cascades and deletes every project. It can't change inside a transaction.
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF;")

        try:
            cursor.execute("BEGIN IMMEDIATE")
            # SQLite can't ALTER COLUMN type, so we use create-copy-drop-rename pattern
            cursor.execute("""
                CREATE TABLE app_user_new (
                    user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cloud_user_id INTEGER UNIQUE,
                    username TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL,
                    classifier_mode TEXT NOT NULL DEFAULT 'local' CHECK (classifier_mode IN ('local','cloud')),
                    lease_token_hash TEXT,
                    lease_expires_at TEXT,
                    last_login_at TEXT,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                )
            """)
            
            # Copy data with CAST
            cursor.execute("""
                INSERT INTO app_user_new (user_id, cloud_user_id, username, display_name, classifier_mode, lease_token_hash, lease_expires_at, last_login_at, created_at)
                SELECT user_id, CAST(cloud_user_id AS INTEGER), username, display_name, classifier_mode, lease_token_hash, lease_expires_at, last_login_at, created_at
                FROM app_user
            """)
            
            cursor.execute("DROP TABLE app_user")
            cursor.execute("ALTER TABLE app_user_new RENAME TO app_user")
            
            # Recreate indexes (if any were on app_user)
            # Note: The original schema didn't have explicit indexes on app_user, but we ensure the UNIQUE constraint is preserved
            
            if cursor.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("foreign key check failed after rebuilding app_user")

            cursor.execute("INSERT INTO schema_version (version) VALUES (2)")
            conn.commit()
            print("✅ Migration 2 completed successfully")
        except Exception as e:
            print(f"❌ Migration 2 failed: {e}")
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON;")

    # Migration 3: revision counter for safe saves; reordering no longer counts as an edit
    if current_version < 3:
        print("🔄 Running migration 3: Add node.revision...")
        cursor = conn.cursor()
        try:
            conn.commit()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("ALTER TABLE node ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
            cursor.execute("DROP TRIGGER IF EXISTS trg_node_touch_update")
            cursor.execute("""
                CREATE TRIGGER trg_node_touch_update
                AFTER UPDATE OF name, content, url, file_path, parent_id ON node
                FOR EACH ROW
                BEGIN
                    UPDATE node SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE node_id = NEW.node_id;
                    UPDATE project SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE project_id = NEW.project_id;
                END
            """)
            cursor.execute("INSERT INTO schema_version (version) VALUES (3)")
            conn.commit()
            print("✅ Migration 3 completed successfully")
        except Exception as e:
            print(f"❌ Migration 3 failed: {e}")
            conn.rollback()
            raise
    
    # Migration 4: the library holds its text and its progress
    if current_version < 4:
        print("🔄 Running migration 4: Library text and status...")
        cursor = conn.cursor()
        try:
            conn.commit()
            cursor.execute("BEGIN IMMEDIATE")
            for column in (
                "kind TEXT NOT NULL DEFAULT 'txt'",
                "size_bytes INTEGER NOT NULL DEFAULT 0",
                "sha256 TEXT",
                "status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','extracting','waiting_model','embedding','ready','failed'))",
                "error_code TEXT",
                "n_words INTEGER NOT NULL DEFAULT 0",
            ):
                cursor.execute(f"ALTER TABLE library_book ADD COLUMN {column}")
            cursor.execute("ALTER TABLE library_chunk ADD COLUMN text TEXT NOT NULL DEFAULT ''")
            cursor.execute("CREATE UNIQUE INDEX idx_library_book_file ON library_book(user_id, sha256)")
            cursor.execute("INSERT INTO schema_version (version) VALUES (4)")
            conn.commit()
            print("✅ Migration 4 completed successfully")
        except Exception as e:
            print(f"❌ Migration 4 failed: {e}")
            conn.rollback()
            raise

    # Migration 5: remembered paragraph vectors, so self-echo only computes what changed
    if current_version < 5:
        print("🔄 Running migration 5: Paragraph vectors...")
        cursor = conn.cursor()
        try:
            conn.commit()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("CREATE TABLE paragraph_vector (hash TEXT NOT NULL, model TEXT NOT NULL, vector BLOB NOT NULL, PRIMARY KEY (hash, model))")
            cursor.execute("INSERT INTO schema_version (version) VALUES (5)")
            conn.commit()
            print("✅ Migration 5 completed successfully")
        except Exception as e:
            print(f"❌ Migration 5 failed: {e}")
            conn.rollback()
            raise

    # Migration 6: word index of the library, used together with the search model
    if current_version < 6:
        print("🔄 Running migration 6: Library word index...")
        from arabic import stems
        cursor = conn.cursor()
        try:
            conn.commit()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("CREATE VIRTUAL TABLE library_words USING fts5(stems)")
            for row in conn.execute("SELECT lib_chunk_id, text FROM library_chunk").fetchall():
                cursor.execute("INSERT INTO library_words (rowid, stems) VALUES (?, ?)", (row["lib_chunk_id"], " ".join(stems(row["text"]))))
            cursor.execute("""
                CREATE TRIGGER trg_library_chunk_words AFTER DELETE ON library_chunk
                BEGIN DELETE FROM library_words WHERE rowid = OLD.lib_chunk_id; END
            """)
            cursor.execute("INSERT INTO schema_version (version) VALUES (6)")
            conn.commit()
            print("✅ Migration 6 completed successfully")
        except Exception as e:
            print(f"❌ Migration 6 failed: {e}")
            conn.rollback()
            raise

    # Migration 7: the trained classifier, and AI results that can be opened again.
    # GENRE_TYPE was seeded in the order of the classifier's answers: id = place + 1.
    if current_version < 7:
        print("🔄 Running migration 7: Classifier and saved AI results...")
        cursor = conn.cursor()
        try:
            conn.commit()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("ALTER TABLE suggestion ADD COLUMN batch TEXT")    # results of one request share it
            cursor.execute("ALTER TABLE suggestion ADD COLUMN about TEXT")    # the text it was made for
            cursor.execute("CREATE INDEX idx_suggestion_batch ON suggestion(node_id, batch)")
            cursor.execute("""INSERT OR IGNORE INTO MODEL (name, version_tag, local_path, is_production, created_at)
                              VALUES ('echo-arabert', 'v24', 'models/echo-arabert', 1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))""")
            cursor.execute("INSERT INTO schema_version (version) VALUES (7)")
            conn.commit()
            print("✅ Migration 7 completed successfully")
        except Exception as e:
            print(f"❌ Migration 7 failed: {e}")
            conn.rollback()
            raise

    # Migration 8: which suggestions the writer picks, so those come first next time
    if current_version < 8:
        print("🔄 Running migration 8: Picked words...")
        cursor = conn.cursor()
        try:
            conn.commit()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("""CREATE TABLE word_choice (
                user_id INTEGER NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
                before TEXT NOT NULL, text TEXT NOT NULL, used INTEGER NOT NULL, last_used TEXT NOT NULL,
                PRIMARY KEY (user_id, before, text)) WITHOUT ROWID""")
            cursor.execute("INSERT INTO schema_version (version) VALUES (8)")
            conn.commit()
            print("✅ Migration 8 completed successfully")
        except Exception as e:
            print(f"❌ Migration 8 failed: {e}")
            conn.rollback()
            raise

    # Migration 9: words the writer told the spell checker are right
    if current_version < 9:
        print("🔄 Running migration 9: Own dictionary...")
        cursor = conn.cursor()
        try:
            conn.commit()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("""CREATE TABLE user_word (
                user_id INTEGER NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
                word TEXT NOT NULL, PRIMARY KEY (user_id, word)) WITHOUT ROWID""")
            cursor.execute("INSERT INTO schema_version (version) VALUES (9)")
            conn.commit()
            print("✅ Migration 9 completed successfully")
        except Exception as e:
            print(f"❌ Migration 9 failed: {e}")
            conn.rollback()
            raise

    # Migration 10: what the classifier says of every passage and paragraph, used by the search
    if current_version < 10:
        print("🔄 Running migration 10: Classified passages...")
        cursor = conn.cursor()
        try:
            conn.commit()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("ALTER TABLE library_chunk ADD COLUMN scores BLOB")
            cursor.execute("CREATE INDEX idx_library_chunk_unread ON library_chunk(lib_book_id) WHERE scores IS NULL")
            cursor.execute("CREATE TABLE paragraph_scores (hash TEXT NOT NULL, model TEXT NOT NULL, scores BLOB NOT NULL, PRIMARY KEY (hash, model))")
            cursor.execute("INSERT INTO schema_version (version) VALUES (10)")
            conn.commit()
            print("✅ Migration 10 completed successfully")
        except Exception as e:
            print(f"❌ Migration 10 failed: {e}")
            conn.rollback()
            raise

    print(f"✅ Database is at schema version: {get_current_schema_version(conn)}")
    conn.close()

run_migrations()
