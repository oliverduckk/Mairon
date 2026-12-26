"""Disposable data and recording boundaries for Phase 13.1. No product imports at load."""
from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
from collections import Counter
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from types import FunctionType, SimpleNamespace
from unittest.mock import patch


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def report(case, **values):
    # Only synthetic counters, relative fixture names, digests and closed labels.
    print("PHASE13_1_SOURCE " + json.dumps({"case": case, **values}, sort_keys=True, separators=(",", ":")))


_ACTIVE = {
    "application_service", "desktop_app", "desktop_agent", "main", "core", "continuity",
    "memory", "ai", "research", "tools", "voice", "alarms", "routine", "personality",
    "dotenv", "ollama", "openai", "google", "google_auth_oauthlib", "googleapiclient",
    "tavily", "sounddevice", "windows_app_identity",
}


class Denied(AssertionError):
    pass


class Attempts:
    """No paths, arguments, messages, exceptions or account data in the ledger."""
    def __init__(self):
        self.count = Counter()

    def reject(self, family):
        self.count[family] += 1
        raise Denied(family)

    def trap(self, family):
        def deny(*args, **kwargs):
            self.reject(family)
        return deny

    def audit(self, event, args):
        if event == "open" or event.startswith(("os.", "shutil.", "tempfile.")):
            self.reject("file")
        if event.startswith(("sqlite3.", "socket.", "subprocess.", "winreg.", "webbrowser.")):
            self.reject(event.partition(".")[0])
        if event == "import" and args[0].partition(".")[0] in _ACTIVE:
            self.reject("import")


# One hook for the test process. Never retain fixture or module references after a run.
_armed = None


def _audit(event, args):
    if _armed is not None:
        _armed.audit(event, args)


sys.addaudithook(_audit)


@contextmanager
def import_fence(attempts):
    original = builtins.__import__

    def checked(name, *args, **kwargs):
        if name.partition(".")[0] in _ACTIVE:
            attempts.reject("import")
        return original(name, *args, **kwargs)

    with patch.object(builtins, "__import__", checked):
        yield


def isolated_import():
    """Called once per cold script process, before loading any application fixture."""
    attempts = Attempts()
    assert "diagnostic_projection" not in sys.modules
    assert not {"application_service", "desktop_app", "desktop_agent", "core", "research"} & sys.modules.keys()
    loaded = set(sys.modules)
    opened = []
    enabled = True

    def cold_io(event, args):
        if not enabled:
            return
        if event == "open":
            name = os.fsdecode(args[0]) if isinstance(args[0], (str, bytes)) else ""
            if (name.endswith((".pyc", ".py", ".pyd")) and
                    (Path(name).name == "diagnostic_projection.py"
                     or Path(name).name.startswith("diagnostic_projection.")
                     or Path(name).is_relative_to(sys.base_prefix))):
                opened.append(1)
                return
        if event not in {"os.listdir", "os.scandir"}:
            attempts.audit(event, args)

    sys.addaudithook(cold_io)
    try:
        with import_fence(attempts), patch.object(os, "getenv", attempts.trap("environment")), \
                patch.object(type(os.environ), "__getitem__", attempts.trap("environment")), \
                patch.object(threading.Thread, "start", attempts.trap("thread")):
            import diagnostic_projection
    finally:
        enabled = False
    assert all(name.partition(".")[0] not in _ACTIVE for name in set(sys.modules) - loaded)
    assert not attempts.count
    report("S01", cold_import=True, library_opens=len(opened), attempts=dict(attempts.count))
    return diagnostic_projection


def offline_modules():
    """Install inert SDK/audio boundaries before importing the desktop for UI tests."""
    import s1_offline_bootstrap as stubs
    guard = Attempts()
    setup = Counter()

    def no_dotenv(*args, **kwargs):
        setup["dotenv_stub"] += 1
        return False

    stubs._stub("dotenv", load_dotenv=no_dotenv)
    stubs._stub("voice.gui_voice", VoiceRuntime=guard.trap("voice"))
    import desktop_app
    import application_service
    from continuity import conversation_journal, chat_session_store
    from memory import memory_store, preference_store
    from personality import opinion_ledger, relationship_state
    from research import research_jobs
    from tools import gmail_tools, calendar_tools
    assert not guard.count
    report("setup", pre_measurement_stubs=dict(setup))
    return SimpleNamespace(ui=desktop_app, app=application_service, journal=conversation_journal,
                           chat=chat_session_store, memory=memory_store, pref=preference_store,
                           opinion=opinion_ledger, social=relationship_state, jobs=research_jobs,
                           gmail=gmail_tools, calendar=calendar_tools, guard=guard, setup=setup)


def _boundaries(modules):
    # Trap function aliases by origin, including direct imports into APP and UI.
    families = {"core": "core", "ai": "provider", "memory": "memory",
                "personality": "personal", "continuity": "history", "tools": "tool",
                "research": "research", "voice": "voice", "windows_app_identity": "startup"}
    for name, mod in tuple(sys.modules.items()):
        if mod is None or name.partition(".")[0] not in _ACTIVE:
            continue
        for key, value in tuple(vars(mod).items()):
            if isinstance(value, FunctionType):
                origin = value.__module__.partition(".")[0]
                if origin in families:
                    yield mod, key, families[origin]
            if key in {"load_dotenv", "Credentials", "InstalledAppFlow", "Request", "build"}:
                yield mod, key, "credential"
            if key in {"Client", "OpenAI", "TavilyClient", "VoiceRuntime"}:
                yield mod, key, "client"
    for owner, family in ((modules.app.MaironApplication, "application"),
                          (modules.app.MaironCore, "core"),
                          (modules.ui.DesktopAgentProcessManager, "agent")):
        for key, value in vars(owner).items():
            if isinstance(value, FunctionType) and key != "_emit_event":
                yield owner, key, family
    for key in ("_bootstrap", "_send", "_resolve_approval", "_poll_research_deliveries",
                "_poll_events", "_new_chat", "_open_chat", "_rename_chat", "_delete_chat",
                "_refresh_current_chat_title", "_refresh_recent_chats", "_on_history_search_changed",
                "_persist_sidebar_width", "_schedule_sidebar_width_save", "_toggle_voice",
                "_start_speaking", "_on_close"):
        yield modules.ui.MaironDesktopApp, key, "active_ui"
    for key in ("_load_sidebar_width", "_save_sidebar_width", "main"):
        yield modules.ui, key, "settings"
    for owner, names, family in (
        (os, ("stat", "lstat", "access", "listdir", "scandir", "open", "mkdir", "remove",
              "unlink", "rename", "replace", "chmod", "utime"), "file"),
        (os, ("getenv",), "environment"), (type(os.environ), ("__getitem__",), "environment"),
        (builtins, ("open",), "file"), (io, ("open",), "file"),
        (threading.Thread, ("start",), "thread"), (subprocess, ("Popen",), "process"),
        (socket, ("socket", "create_connection", "getaddrinfo"), "network"),
        (sqlite3, ("connect",), "sqlite3"),
        (modules.ui.tk.Misc, ("clipboard_append", "clipboard_clear"), "clipboard"),
    ):
        for name in names:
            yield owner, name, family


@contextmanager
def armed(modules):
    global _armed
    attempts = Attempts()
    originals = {}
    try:
        for owner, name, family in list(_boundaries(modules)):
            if (owner, name) not in originals:
                originals[owner, name] = getattr(owner, name)
                setattr(owner, name, attempts.trap(family))
        with import_fence(attempts):
            _armed = attempts
            yield attempts, tuple(originals)
    finally:
        _armed = None
        for (owner, name), value in reversed(originals.items()):
            setattr(owner, name, value)
    assert not modules.guard.count


@contextmanager
def redirect(modules, root):
    data, private = root / "data", root / "data" / "private"
    paths = SimpleNamespace(
        root=root, data=data, private=private, chat=private / "chat_sessions.db",
        journal=private / "conversation_journal.db", jobs=private / "research_jobs.sqlite3",
        memory=data / "mairon.db", social=private / "social_context.json",
        opinion=private / "mairon_opinions.json",
    )
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {
            "MAIRON_PROJECT_ROOT": str(root), "MAIRON_RESEARCH_JOB_DB": str(paths.jobs),
            "MAIRON_DESKTOP_AGENT_SECRET_PATH": str(private / "desktop_agent_secret.txt"),
            "MAIRON_DESKTOP_NODE_REGISTRY_PATH": str(private / "registry.json"),
            "MAIRON_BACKGROUND_RESEARCH_ENABLED": "0",
        }))
        for mod in (modules.ui, modules.app, modules.journal, modules.chat, modules.memory,
                    modules.pref, modules.opinion, modules.social, modules.calendar, modules.gmail):
            for key, value in (("PROJECT_ROOT", root), ("DATA_DIR", data), ("PRIVATE_DATA_DIR", private),
                               ("DB_PATH", paths.memory), ("JOURNAL_DB_PATH", paths.journal),
                               ("CHAT_SESSION_DB_PATH", paths.chat), ("OPINION_LEDGER_PATH", paths.opinion),
                               ("SOCIAL_CONTEXT_PATH", paths.social), ("GOOGLE_DATA_DIR", data / "google"),
                               ("CREDENTIALS_PATH", data / "google" / "credentials.json"),
                               ("TOKEN_PATH", data / "google" / ("gmail_token.json" if mod is modules.gmail
                                                                 else "token.json")),
                               ("DESKTOP_UI_STATE_PATH", data / "desktop_ui_state.json")):
                if hasattr(mod, key):
                    stack.enter_context(patch.object(mod, key, value))
        assert modules.jobs.research_job_database_path() == paths.jobs
        yield paths


def filesystem(root):
    rows = {}
    for path in sorted(root.rglob("*")):
        stat = path.stat()
        key = path.relative_to(root).as_posix()
        if path.is_dir():
            rows[key] = ("directory", stat.st_mtime_ns, stat.st_mode)
            continue
        try:
            content = hashlib.sha256(path.read_bytes()).hexdigest()
        except PermissionError:
            # Windows enforces the WAL index's lock bytes, including the
            # dead-man-switch byte. Hash both remaining spans unbuffered.
            if os.name != "nt" or not path.name.endswith("-shm") or stat.st_size <= 129:
                raise
            with path.open("rb", buffering=0) as handle:
                first = handle.read(120)
                handle.seek(129)
                second = handle.read(stat.st_size - 129)
            assert len(first) == 120 and len(second) == stat.st_size - 129
            content = "omitting_locked_120_128:" + hashlib.sha256(first + second).hexdigest()
        rows[key] = (stat.st_size, stat.st_mtime_ns, stat.st_mode, content)
    return rows


@contextmanager
def database(path):
    with closing(sqlite3.connect(path, timeout=0)) as conn, conn:
        yield conn


TIME = "2026-01-01T00:00:00+00:00"
FUTURE = "2099-01-01T00:00:00+00:00"
OPINION_QUERY = "What do you think of Silver Aster?"
CANARY = "PRIVATE_FIXTURE_ONLY"


def _jobs(conn, legacy=False):
    delivery = {"stage": "final_synthesis_complete", "next_stage": "delivery", "user_ready": True}
    verified = {"user_ready": True, "final_report_verified": True, "final_report_text": CANARY}
    repair = {"report_text": "First sentence. Second sentence.", "repair_attempt_count": 0,
              "verification": {"supported": False, "violations": ["unsupported public factual claim"],
                               "sentence_assessments": [{"index": 1, "supported": True},
                                                        {"index": 2, "supported": False}]}}
    rows = (
        ("resume", "paused", {"next_stage": "final_synthesis"}, {}),
        ("cap", "paused", {"stage": "deep_research_review_required", "next_stage": "research_review_required",
                           "quality": {"minimum_floor_met": True, "maximum_rounds_reached": True},
                           "review_reason": "safety cap was reached"}, {}),
        ("repair", "paused", {"stage": "final_synthesis_review_required",
                              "next_stage": "synthesis_review_required"}, {"final_synthesis": repair}),
        ("admit", "queued", {}, {}), ("expired", "running", {}, {}),
        ("pending", "completed", delivery, verified), ("held", "completed", delivery, verified),
    )
    for key, status, checkpoint, result in rows:
        conn.execute("""INSERT INTO research_jobs
            (id,created_at,updated_at,status,topic,topic_key,goal,original_request,source,
             priority,depth,checkpoint_json,result_json,metadata_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (key, TIME, TIME, status, CANARY, key, CANARY, CANARY, "explicit_request",
                      "background", "deep", json.dumps(checkpoint), json.dumps(result), "{}"))
    if not legacy:
        conn.execute("""UPDATE research_jobs SET lease_owner='offline-worker', lease_expires_at=?,
                      attempt_count=3 WHERE id='expired'""", ("2001-01-01T00:00:00+00:00",))
        conn.execute("""UPDATE research_jobs SET delivery_status='claimed',delivery_claim_owner='offline-ui',
                      delivery_claim_expires_at=?, delivery_attempt_count=2 WHERE id='held'""", (FUTURE,))


def legacy_stores(paths):
    paths.private.mkdir(parents=True)
    with database(paths.journal) as conn:
        conn.execute("""CREATE TABLE conversation_turns (id INTEGER PRIMARY KEY AUTOINCREMENT,
                     session_id TEXT NOT NULL,created_at TEXT NOT NULL,channel TEXT NOT NULL,
                     user_text TEXT NOT NULL,assistant_text TEXT NOT NULL)""")
        conn.execute("INSERT INTO conversation_turns VALUES (1,'old',?,'text',?,?)", (TIME, CANARY, CANARY))
    with database(paths.chat) as conn:
        conn.executescript("""CREATE TABLE chat_sessions (session_id TEXT PRIMARY KEY,created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,title TEXT NOT NULL,core_state_json TEXT);
            CREATE TABLE chat_turns (id INTEGER PRIMARY KEY AUTOINCREMENT,session_id TEXT NOT NULL,
              created_at TEXT NOT NULL,channel TEXT NOT NULL,user_text TEXT NOT NULL,assistant_text TEXT NOT NULL,
              response_ms REAL,FOREIGN KEY(session_id) REFERENCES chat_sessions(session_id) ON DELETE CASCADE);""")
        conn.execute("INSERT INTO chat_sessions VALUES ('old',?,?,?,NULL)", (TIME, TIME, CANARY))
    with database(paths.jobs) as conn:
        conn.execute("""CREATE TABLE research_jobs (id TEXT PRIMARY KEY,created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,status TEXT NOT NULL,topic TEXT NOT NULL,topic_key TEXT NOT NULL,
            goal TEXT NOT NULL,original_request TEXT NOT NULL,source TEXT NOT NULL,priority TEXT NOT NULL,
            depth TEXT NOT NULL,checkpoint_json TEXT NOT NULL,result_json TEXT NOT NULL,
            metadata_json TEXT NOT NULL,error_text TEXT)""")
        _jobs(conn, legacy=True)
    with database(paths.memory) as conn:
        conn.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY,memory TEXT NOT NULL UNIQUE)")
    paths.opinion.write_text('{"opinions":{}}', encoding="utf-8")
    paths.social.write_text('{"recent_events":[]}', encoding="utf-8")


def current_stores(modules, paths, *, populated=True):
    paths.private.mkdir(parents=True)
    modules.journal.initialise_journal()
    modules.chat.initialise_chat_sessions()
    modules.jobs.initialise_research_job_store()
    modules.memory.init_memory_db()
    modules.pref.initialise_preference_store()
    paths.opinion.write_text(json.dumps(modules.opinion._default_state()), encoding="utf-8")
    social = modules.social._default_state()
    if populated:
        event = dict(event_type="user_insulted_mairon", theme_id="reciprocal_insult",
                     summary=CANARY, source_excerpt=CANARY, created_at=TIME, expires_at=FUTURE)
        social["recent_events"] = [dict(event, event_id="eligible", usage_count=0),
                                   dict(event, event_id="supplied", usage_count=1)]
    paths.social.write_text(json.dumps(social), encoding="utf-8")
    with database(paths.chat) as conn:
        modules.chat._ensure_projection_receipts(conn)
        if populated:
            conn.execute("INSERT INTO chat_sessions VALUES ('old',?,?,?,'auto','{}')", (TIME, TIME, CANARY))
            conn.execute("INSERT INTO chat_turns VALUES (1,'old',?,'research',?,?,0.0)", (TIME, CANARY, CANARY))
            conn.execute("INSERT INTO chat_projection_receipts VALUES ('old','operation',1)")
    if populated:
        with database(paths.journal) as conn:
            for group, prompt, answer in (
                ("explicit", "My top 2 books are Cedar and Larch", CANARY),
                ("context", "What are your top 2 games?", "What about you?"),
                ("context", "Azure and Bronze", CANARY),
                ("opinion", OPINION_QUERY, CANARY),
            ):
                conn.execute("""INSERT INTO conversation_turns
                    (session_id,created_at,channel,user_text,assistant_text) VALUES (?,?,'text',?,?)""",
                             (group, TIME, prompt, answer))
        with database(paths.jobs) as conn:
            _jobs(conn)


def oversized_stores(modules, paths):
    current_stores(modules, paths, populated=False)
    large = CANARY * 60000
    with database(paths.journal) as journal, database(paths.chat) as chat, \
            database(paths.jobs) as jobs, database(paths.memory) as memory:
        chat.execute("INSERT INTO chat_sessions VALUES ('old',?,?,?,'auto','{}')", (TIME, TIME, large))
        for index in range(1, 1002):
            value = large if index == 1001 else CANARY
            row = (index, "old", TIME, "text", CANARY, value, 0.5 if index == 1 else None)
            journal.execute("INSERT INTO conversation_turns VALUES (?,?,?,?,?,?,?)", row)
            chat.execute("INSERT INTO chat_turns VALUES (?,?,?,?,?,?,?)", row)
            jobs.execute("""INSERT INTO research_jobs
                (id,created_at,updated_at,status,topic,topic_key,goal,original_request,source,
                 priority,depth,checkpoint_json,result_json,metadata_json)
                VALUES (?,?,?,'paused',?,?,?,?,?,'background','deep','{}',?,'{}')""",
                         (str(index), TIME, TIME, CANARY, CANARY, CANARY, CANARY, "offline", value))
            memory.execute("INSERT INTO memories (memory) VALUES (?)", (value + str(index),))
    paths.social.write_text(json.dumps({"recent_events": [CANARY] * 1000 + [large]}), encoding="utf-8")
    paths.opinion.write_text(json.dumps({"opinions": {str(i): CANARY for i in range(1001)}}), encoding="utf-8")
