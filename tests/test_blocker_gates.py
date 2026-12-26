"""Tests of the blocker gates (ADR-0090): the thread-role map, the claim-type checks, the vote and their place in a debate round."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness.common import demoted_tail  # noqa: E402
from llmorch import blocker_gates as bg  # noqa: E402
from llmorch import debate, orchestrator, thread_roles  # noqa: E402
from llmorch.adjudication import normalize_agent_output  # noqa: E402
from llmorch.diff_reader import hunks, post_image  # noqa: E402
from support import REVIEWER_CLEAN, NoSleep, fake_ollama, quoted  # noqa: E402
from tasks.tribunal_worker import profile_of  # noqa: E402

BRIDGE = """#include <QObject>
class Bridge : public QObject {
    int m_seen = 0;
    int m_shown = 0;
    std::atomic<int> m_hits{0};
    void start();
};
void Bridge::onFrame(const frame_t* f, void* user) {
    Bridge* self = static_cast<Bridge*>(user);
    self->m_seen = f->n;
    self->m_hits.fetch_add(1);
    QMetaObject::invokeMethod(self, [self]() { self->m_shown = self->m_seen; }, Qt::QueuedConnection);
}
void Bridge::start() {
    register_frame_callback(m_session, &Bridge::onFrame, this);
    m_shown = 0;
}
"""
PATH = "app/bridge.cpp"


def added(path, text):
    lines = text.rstrip("\n").split("\n")
    body = "".join(f"+{line}\n" for line in lines)
    return f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}"


BRIDGE_DIFF = added(PATH, BRIDGE)
CHANGE_DIFF = (f"--- a/{PATH}\n+++ b/{PATH}\n@@ -1,4 +1,4 @@\n"
               " int keep = 1;\n-check(n);\n+other(n);\n"
               " strncpy(e.name, src, sizeof(e.name) - 1);\n"
               " memcpy(out, src, n);\n")
COPY_PATH = "app/copy.cpp"
COPY = ("memcpy(dst, src.data, sizeof(src.data));\n"
        "Item *items = (Item *)malloc(count * sizeof(Item));\n"
        "strncpy(dst, src, sizeof(src) - 1);\n"
        "memcpy(out, src, std::min(n, sizeof(out)));\n"
        "snprintf(buf, sizeof(buf), \"%s\", name);\n"
        "strlcpy(dst, src, sizeof(dst));\n"
        "strncpy(dst, src, sizeof(dst) - 1 + extra);\n"
        "strncpy(dst, src, sizeof(dst));\n"
        "wcsncpy(dst, src, sizeof(dst) - 1);\n"
        "memcpy(dst, src, len); // TODO clamp len\n")
WORKER_PATH = "core/worker.cpp"
WORKER_CLASS = ("#include <QThread>\nclass Worker : public QThread {\n    Q_OBJECT\npublic:\n"
                "    void run() override;\n    int count() const;\nprivate:\n    int m_count = 0;\n};\n")
WORKER_RUN = "void Worker::run() { while (true) { m_count += 1; } }\n"
WORKER_COUNT = "int Worker::count() const { return m_count; }\n"
PANEL = ("#include <QWidget>\nclass Worker : public QObject {\n    Q_OBJECT\npublic:\n"
         "    void process();\n    int m_done = 0;\n};\n"
         "class Panel : public QWidget {\npublic:\n    void start();\n    int done() const;\n"
         "    void reset();\n    Worker *m_worker;\n    QThread m_thread;\n    int m_shown = 0;\n};\n"
         "void Worker::process() { m_done += 1; }\n"
         "void Panel::start() { m_worker = new Worker; m_worker->moveToThread(&m_thread); }\n"
         "int Panel::done() const { return m_worker->m_done; }\n"
         "void Panel::reset() { m_shown = 0; }\n")
LOADER = ("#include <QObject>\nclass Loader : public QObject {\npublic:\n    void load();\n"
          "    void go();\n    int n() const;\n    int m_n = 0;\n};\n"
          "void Loader::load() { m_n = 1; }\n"
          "void Loader::go() { QtConcurrent::run(this, &Loader::load); }\n"
          "int Loader::n() const { return m_n; }\n")
DIALOG = ("#include <QDialog>\nclass Dialog : public QDialog {\npublic:\n    void run();\n"
          "    int m_x = 0;\n};\nvoid Dialog::run() { m_x = 1; }\n")
METER_PATH = "app/meter.cpp"
METER = ("class Meter {\n    int m_size;\npublic:\n    Meter() {}\n"
         "    int size() const { return m_size; }\n};\n")


def ctx(diff=BRIDGE_DIFF, gates=bg.ALL_GATES, index=None, vote=(2, 5)):
    return bg.gate_context(diff, index or {}, None, gates, vote)


def ev(claim, quote, file=PATH):
    return {"file": file, "quote": quote, "assertion": claim, "claim": f"claim: {claim}"}


def reply(*blockers):
    out, _ = normalize_agent_output({**REVIEWER_CLEAN, "blockers": list(blockers)}, "reviewer")
    return out


class ThreadRoleTests(unittest.TestCase):
    def test_a_registered_callback_runs_on_a_worker_and_its_posted_lambda_on_the_gui(self):
        roles = thread_roles.access_roles({PATH: BRIDGE})
        self.assertEqual(roles["m_seen"], {"gui", "worker"})
        self.assertEqual(roles["m_shown"], {"gui"})

    def test_a_thread_lambda_and_what_it_calls_run_on_a_worker(self):
        text = ("#include <QObject>\nvoid B::load() { m_n = 1; }\n"
                "void B::go() { m_t = std::thread([this]() { load(); }); }\n")
        self.assertEqual(thread_roles.access_roles({PATH: text})["m_n"], {"gui", "worker"})

    def test_a_function_of_a_file_without_qt_has_no_role(self):
        text = "void f(void) { g_count = 1; }\n"
        self.assertEqual(thread_roles.access_roles({"core/x.c": text})["g_count"], {""})

    def test_a_function_whose_thread_no_rule_places_has_no_role(self):
        text = WORKER_CLASS + WORKER_RUN + WORKER_COUNT
        self.assertEqual(thread_roles.file_roles(text)[1], {"run": set(), "count": {"gui"}})
        self.assertEqual(thread_roles.access_roles({WORKER_PATH: text})["m_count"], {"", "gui"})
        self.assertEqual(thread_roles.file_roles(PANEL)[1],
                         {"process": set(), "start": {"gui"}, "done": {"gui"}, "reset": {"gui"}})
        self.assertEqual(thread_roles.file_roles(LOADER)[1],
                         {"load": set(), "go": {"gui"}, "n": {"gui"}})
        self.assertEqual(thread_roles.file_roles(DIALOG)[1], {"run": {"gui"}})


class ThreadGateTests(unittest.TestCase):
    def test_a_race_on_state_only_the_gui_uses_is_gated(self):
        c = ctx()
        cases = [("Data race on m_shown between threads", "m_shown = 0;", True),
                 ("Data race on m_shown and m_hits", "m_shown = 0;", True),
                 ("Data race on m_seen across threads", "self->m_seen = f->n;", False),
                 ("m_shown is never reset", "m_shown = 0;", False),
                 ("Data race on m_hits", "self->m_hits.fetch_add(1);", False),
                 ("Data race on m_gone", "m_shown = 0;", True)]
        for claim, quote, gated in cases:
            with self.subTest(claim=claim):
                self.assertEqual(bg.thread_gate(ev(claim, quote), c), gated)

    def test_a_race_with_a_thread_no_rule_places_is_not_gated(self):
        helper = WORKER_CLASS + ("void Worker::step() { m_count += 1; }\n"
                                 "void Worker::run() { while (true) { step(); } }\n") + WORKER_COUNT
        moved_unread = PANEL.replace("m_worker = new Worker; m_worker->", "makeWorker()->")
        race = "m_count is written in Worker::run on the QThread and read in count() on the " \
               "GUI thread with no lock: a data race"
        cases = [("a QThread run", {WORKER_PATH: WORKER_CLASS + WORKER_RUN + WORKER_COUNT},
                  race, WORKER_RUN.strip(), False),
                 ("a function run calls", {WORKER_PATH: helper},
                  race, "void Worker::step() { m_count += 1; }", False),
                 ("a QRunnable run",
                  {WORKER_PATH: (WORKER_CLASS + WORKER_RUN + WORKER_COUNT).replace(
                      "public QThread", "public QObject, public QRunnable")},
                  race, WORKER_RUN.strip(), False),
                 ("a run whose class no file declares",
                  {WORKER_PATH: "#include <QObject>\nint m_count = 0;\n" + WORKER_RUN + WORKER_COUNT},
                  race, WORKER_RUN.strip(), False),
                 ("a run whose class is declared in another changed file",
                  {"core/worker.h": WORKER_CLASS,
                   WORKER_PATH: "#include <QDebug>\n" + WORKER_RUN + WORKER_COUNT},
                  race, WORKER_RUN.strip(), False),
                 ("a run whose class another changed file declares with no thread base",
                  {"app/dialog.h": DIALOG.split("void Dialog::run")[0],
                   PATH: "#include <QDebug>\nvoid Dialog::run() { m_x = 1; }\n"},
                  "Data race on m_x", "void Dialog::run() { m_x = 1; }", True),
                 ("a class passed to moveToThread", {PATH: PANEL},
                  "Data race on m_done: process() writes it on the worker thread",
                  "void Worker::process() { m_done += 1; }", False),
                 ("state of the class that moves it", {PATH: PANEL},
                  "Data race on m_shown", "void Panel::reset() { m_shown = 0; }", True),
                 ("a moved object whose type no file gives", {PATH: moved_unread},
                  "Data race on m_shown", "void Panel::reset() { m_shown = 0; }", False),
                 ("a name passed to QtConcurrent::run", {PATH: LOADER},
                  "Data race on m_n between load() and n()", "void Loader::load() { m_n = 1; }",
                  False),
                 ("a run of a class that derives no thread", {PATH: DIALOG},
                  "Data race on m_x", "void Dialog::run() { m_x = 1; }", True)]
        for name, files, claim, quote, gated in cases:
            with self.subTest(name):
                c = ctx("".join(added(path, text) for path, text in files.items()))
                self.assertEqual(sorted(c.files), sorted(files))
                self.assertEqual(bg.thread_gate(ev(claim, quote, list(files)[-1]), c), gated)

    def test_a_posted_lambda_a_q_name_a_type_or_a_class_the_files_do_not_give_gates_nothing(self):
        process = "void Worker::process() { m_done += 1; }"
        done_race = "Data race on m_done: it is written on the worker thread and read in done() on the GUI thread"
        timer_run = ("void Worker::run() { QTimer t; connect(&t, &QTimer::timeout, [this]() { m_count += 1; });"
                     " t.start(5); exec(); }")
        posted = "void Worker::process() { QTimer::singleShot(10, this, [this]() { m_done += 1; }); }"
        invoked = ("void Worker::process() { QMetaObject::invokeMethod(this, [this]() { m_done += 1; },"
                   " Qt::QueuedConnection); }")
        reset = "void Panel::reset() { QTimer::singleShot(0, this, [this]() { m_shown = 0; }); }"
        start = "void Panel::start() { m_worker = new Worker; m_worker->moveToThread(&m_thread); }"
        port = ("#include <QSerialPort>\nclass Port : public QSerialPort {\npublic:\n    void poll();\n"
                "    int m_rx = 0;\n};\nclass View : public QWidget {\npublic:\n    void add(QObject *obj);\n"
                "    int rx() const;\n    Port *m_port;\n    QThread m_thread;\n};\n"
                "void Port::poll() { m_rx += 1; }\n"
                "void View::add(QObject *obj) { obj->moveToThread(&m_thread); }\n"
                "int View::rx() const { return m_port->m_rx; }\n")
        q_run = "void QAsyncReader::run() { while (true) { m_count += 1; } }"
        ns_run = "void core::Worker::run() { while (true) { m_count += 1; } }"
        race = "Data race on m_count between run() and count()"
        cases = [("a lambda connected inside a QThread run",
                  {WORKER_PATH: WORKER_CLASS + timer_run + "\n" + WORKER_COUNT}, race, timer_run, False),
                 ("a lambda a moved class posts with singleShot", {PATH: PANEL.replace(process, posted)},
                  done_race, posted, False),
                 ("a lambda a moved class posts with invokeMethod", {PATH: PANEL.replace(process, invoked)},
                  done_race, invoked, False),
                 ("a lambda posted when every function is unknown",
                  {PATH: PANEL.replace("m_worker = new Worker; m_worker->", "makeWorker()->").replace(
                      "void Panel::reset() { m_shown = 0; }", reset)}, "Data race on m_shown", reset, False),
                 ("a run of a Q-named class no file declares",
                  {WORKER_PATH: "#include <QObject>\nint m_count = 0;\n" + q_run
                   + "\nint QAsyncReader::count() const { return m_count; }\n"}, race, q_run, False),
                 ("a run of a class on a Q-named base no file declares",
                  {WORKER_PATH: WORKER_CLASS.replace("public QThread", "public QAsyncThread") + WORKER_RUN
                   + WORKER_COUNT}, race, WORKER_RUN.strip(), False),
                 ("a moved QObject and a class on an undeclared Qt base", {PATH: port},
                  "Data race on m_rx: poll() writes it on the port thread and rx() reads it on the GUI thread",
                  "void Port::poll() { m_rx += 1; }", False),
                 ("a moved object a parameter of another function declares",
                  {PATH: PANEL.replace(start, "void Panel::start() { worker->moveToThread(&m_thread); }\n"
                                       "void Panel::log(const QString &worker) { show(worker); }")},
                  done_race, process, False),
                 ("a moved object a product elsewhere reads as a declaration",
                  {PATH: PANEL.replace(start, "void Panel::start() { w->moveToThread(&m_thread); }\n"
                                       "int Panel::area(int h) const { return scale(h * w); }")},
                  done_race, process, False),
                 ("a moved object's type from its class's members",
                  {PATH: PANEL.replace("m_worker = new Worker; ", "")}, "Data race on m_shown",
                  "void Panel::reset() { m_shown = 0; }", True),
                 ("a moveToThread in a body the index does not list",
                  {PATH: PANEL.replace(start, "Panel &Panel::operator<<(Worker *w) { m_worker = w;"
                                       " m_worker->moveToThread(&m_thread); return *this; }")},
                  done_race, process, False),
                 ("a run of a class another namespace's widget shares a name with",
                  {"ui/worker.h": "#include <QWidget>\nnamespace ui {\nclass Worker : public QWidget {\npublic:\n"
                                  "    int m_count = 0;\n};\n}\n",
                   WORKER_PATH: "#include <QDebug>\n" + ns_run
                   + "\nint core::Worker::count() const { return m_count; }\n"}, race, ns_run, False),
                 ("a run of the widget its namespace declares",
                  {"ui/dialog.h": "#include <QDialog>\nnamespace ui {\nclass Dialog : public QDialog {\npublic:\n"
                                  "    int m_x = 0;\n};\n}\n",
                   PATH: "#include <QDebug>\nvoid ui::Dialog::run() { m_x = 1; }\n"},
                  "Data race on m_x", "void ui::Dialog::run() { m_x = 1; }", True)]
        for name, files, claim, quote, gated in cases:
            with self.subTest(name):
                c = ctx("".join(added(path, text) for path, text in files.items()))
                self.assertEqual(bg.thread_gate(ev(claim, quote, list(files)[-1]), c), gated)

    def test_a_thread_start_or_a_post_the_rules_cannot_place_gates_nothing(self):
        loader = ("#include <QObject>\nclass Loader : public QObject {\npublic:\n    void load();\n    void go();\n"
                  "    int n() const;\n    int m_n = 0;\n    QTimer *m_timer;\n    QThreadPool m_pool;\n"
                  "    std::vector<std::thread> m_threads;\n};\n"
                  "struct Job {\n    Loader *l;\n    void operator()() { l->m_n = 1; }\n};\n"
                  "void Loader::load() { m_n = 1; }\nvoid Loader::go() { START }\n"
                  "int Loader::n() const { return m_n; }\n")
        n_race = "Data race on m_n: load() writes it and n() reads it on the GUI thread"
        go = {"QThreadPool start": "QThreadPool::globalInstance()->start([this]() { m_n = 1; });",
              "QRunnable::create": "QThreadPool::globalInstance()->start(QRunnable::create([this]() { load(); }));",
              "QThread::create": "QThread *t = QThread::create([this]() { load(); }); t->start();",
              "QtConcurrent::run with a pool": "QtConcurrent::run(&m_pool, [this]() { load(); });",
              "QtConcurrent::map": "QtConcurrent::map(m_items, &Loader::load);",
              "std::async with a lambda": "auto f = std::async(std::launch::async, [this]() { load(); });",
              "std::async with a member": "auto f = std::async(std::launch::async, &Loader::load, this);",
              "a lambda placed in a thread list": "m_threads.emplace_back([this]() { load(); });",
              "a functor given to std::thread": "std::thread t(Job{this}); t.detach();",
              "a stored lambda passed by name": "auto job = [this]() { load(); }; m_pool.start(job);",
              "a lambda handed to an unknown call": "m_runner.post([this]() { load(); });",
              "a contextless connect": "connect(m_timer, &QTimer::timeout, [this]() { m_n += 1; });"}
        panel = PANEL.replace("    int m_shown = 0;\n", "    int m_shown = 0;\n    void tick();\n")
        start = "void Panel::start() { m_worker = new Worker; m_worker->moveToThread(&m_thread); }"
        shown = "Data race on m_shown: it is written on the worker thread and reset() on the GUI thread"
        posts = {"a queued invokeMethod to a moved worker":
                 "QMetaObject::invokeMethod(m_worker, [this]() { m_shown += 1; }, Qt::QueuedConnection);",
                 "a direct connection to a lambda":
                 "connect(m_worker, &Worker::process, this, [this]() { m_shown += 1; }, Qt::DirectConnection);",
                 "a direct connection to a named slot":
                 "connect(m_worker, &Worker::process, this, &Panel::tick, Qt::DirectConnection);",
                 "a contextless connect to a moved worker":
                 "connect(m_worker, &Worker::process, &Panel::tick);"}
        gauge = ("#include <QQuickItem>\nclass Gauge : public QQuickItem {\npublic:\n"
                 "    QSGNode *updatePaintNode(QSGNode *old, UpdatePaintNodeData *) override;\n"
                 "    void setValue(int v);\n    int m_value = 0;\n};\n"
                 "QSGNode *Gauge::updatePaintNode(QSGNode *old, UpdatePaintNodeData *) { draw(m_value); return old; }\n"
                 "void Gauge::setValue(int v) { m_value = v; update(); }\n")
        cases = [(name, {PATH: loader.replace("START", line)}, n_race, line) for name, line in go.items()]
        cases += [(name, {PATH: panel.replace(start, start[:-2] + " " + line + " }") + "void Panel::tick() { m_shown += 1; }\n"},
                   shown, "void Panel::reset() { m_shown = 0; }") for name, line in posts.items()]
        cases += [("updatePaintNode", {PATH: gauge}, "Data race on m_value between setValue and updatePaintNode",
                   "void Gauge::setValue(int v) { m_value = v; update(); }")]
        for name, files, claim, quote in cases:
            with self.subTest(name):
                c = ctx("".join(added(path, text) for path, text in files.items()))
                self.assertFalse(bg.thread_gate(ev(claim, quote, list(files)[-1]), c))

    def test_a_post_to_a_gui_object_or_a_standard_algorithm_keeps_its_gui_role(self):
        loader = ("#include <QObject>\nclass Loader : public QObject {\npublic:\n    void load();\n    void go();\n"
                  "    int n() const;\n    int m_n = 0;\n    QTimer *m_timer;\n};\n"
                  "void Loader::load() { m_n = 1; }\nvoid Loader::go() { START }\n"
                  "int Loader::n() const { return m_n; }\n")
        lines = {"invokeMethod on this": "QMetaObject::invokeMethod(this, [this]() { m_n = 1; }, Qt::QueuedConnection);",
                 "singleShot with no context": "QTimer::singleShot(0, [this]() { m_n = 1; });",
                 "connect with this as context": "connect(m_timer, &QTimer::timeout, this, [this]() { m_n += 1; });",
                 "a post to a member widget": "QTimer::singleShot(0, m_timer, [this]() { m_n += 1; });",
                 "std::sort": "std::sort(v.begin(), v.end(), [this](int a, int b) { return a < m_n; });",
                 "a local lambda it calls": "auto bump = [this]() { m_n += 1; }; bump();"}
        for name, line in lines.items():
            with self.subTest(name):
                c = ctx(added(PATH, loader.replace("START", line)))
                self.assertTrue(bg.thread_gate(ev("Data race on m_n between load and n()", line), c))

    def test_a_changed_file_left_unread_gates_no_race(self):
        view = ("#include <QWidget>\nclass View : public QWidget {\npublic:\n    int shown() const;\n};\n"
                "int g_total = 0;\nint View::shown() const { return g_total; }\n")
        pump = ("#include <thread>\nvoid pump() {\n    step();\n}\nvoid spin() {\n    step();\n}\n"
                "void begin() { std::thread t(pump); t.detach(); }\n")
        claim = ev("Data race on g_total: pump() adds to it on the worker thread while shown() reads it",
                   "    g_total += 1;", "core/pump.cpp")
        head = "index 1111111..2222222\n--- a/core/pump.cpp\n+++ b/core/pump.cpp\n"
        context = "     step();\n+    g_total += 1;\n }\n"
        for name, body, read in (("its header at its lines", "@@ -3,2 +3,3 @@\n" + context, True),
                                 ("a stale header whose lines match twice", "@@ -13,2 +13,3 @@\n" + context, False),
                                 ("no header and lines that match twice", context, False),
                                 ("no header and an insertion only",
                                  "+void more() { std::thread t([]{ g_total += 1; }); }\n", False)):
            with self.subTest(name):
                c = bg.gate_context(added("app/view.cpp", view) + head + body, {}, lambda path, blob: pump,
                                    bg.ALL_GATES)
                self.assertEqual("core/pump.cpp" in c.files, read)
                self.assertFalse(bg.thread_gate(claim, c))

    def test_without_the_changed_files_nothing_is_gated(self):
        diff = BRIDGE_DIFF.replace("--- /dev/null\n", "index 1111111..2222222\n--- a/x\n", 1)
        c = bg.gate_context(diff, {}, None, bg.ALL_GATES)
        self.assertEqual(c.files, {})
        self.assertFalse(bg.thread_gate(ev("Data race on m_shown", "m_shown = 0;"), c))


class ClaimGateTests(unittest.TestCase):
    def test_a_name_claimed_undefined_is_checked_against_the_index_and_the_files(self):
        c = ctx(BRIDGE_DIFF + added(METER_PATH, METER),
                index={"constants": [{"name": "STATUS_EMPTY"}],
                       "types": [{"name": "frame_t", "members": ["n"]}]})
        cases = [("STATUS_EMPTY is not defined", bg.DEFINED),
                 ("m_seen is undeclared in Bridge", bg.DEFINED),
                 ("f->n is not a member of frame_t", bg.DEFINED),
                 ("m_size is not declared in Meter", bg.DEFINED),
                 ("STATUS_FULL is not defined", None),
                 ("undefined behavior when m_seen wraps", None),
                 ("size() returns m_size, whose value is undefined: the constructor never "
                  "initializes it", None),
                 ("m_size holds an undefined value and is undefined until set", None),
                 ("m_size is undefined in Meter", bg.DEFINED),
                 ("m_size is undefined until set", None),
                 ("reading m_size is undefined because the constructor leaves it unset", None),
                 ("m_size is undefined when size() runs before any setter", None)]
        for claim, outcome in cases:
            with self.subTest(claim=claim):
                self.assertEqual(bg.claim_gate(ev(claim, "m_shown = 0;"), c), outcome)

    def test_an_overrun_claim_on_a_clamping_line_is_gated(self):
        c = ctx(CHANGE_DIFF + added(COPY_PATH, COPY))
        clamp, plain = "strncpy(e.name, src, sizeof(e.name) - 1);", "memcpy(out, src, n);"
        lines = COPY.rstrip("\n").split("\n")
        sized, product, src_size, bounded, printf, lcpy, extra, whole, wide, todo = lines
        cases = [("buffer overflow in strncpy", clamp, PATH, None),
                 ("buffer overflow in memcpy", plain, PATH, None),
                 ("overflow from a data race on e", clamp, PATH, None),
                 ("memcpy copies sizeof(src.data) bytes into dst, which is only 64 bytes, so it "
                  "writes past the end of dst", sized, COPY_PATH, None),
                 ("count * sizeof(Item) overflows size_t for a large count", product, COPY_PATH,
                  None),
                 ("strncpy overflows dst: its bound is the size of src", src_size, COPY_PATH, None),
                 ("buffer overflow in memcpy", bounded, COPY_PATH, bg.CLAMPED),
                 ("buffer overflow in snprintf", printf, COPY_PATH, bg.CLAMPED),
                 ("buffer overflow in strlcpy", lcpy, COPY_PATH, bg.CLAMPED),
                 ("strncpy overflows dst by extra bytes", extra, COPY_PATH, None),
                 ("strncpy leaves dst unterminated and the read overruns it", whole, COPY_PATH,
                  None),
                 ("wcsncpy overflows dst: its bound is in bytes", wide, COPY_PATH, None),
                 ("memcpy overflows dst", todo, COPY_PATH, None),
                 ("strncpy leaves e.name unterminated and strlen reads past the end", clamp, PATH, None),
                 ("snprintf leaves buf unterminated and the read runs past the end", printf, COPY_PATH,
                  bg.CLAMPED)]
        for claim, quote, file, outcome in cases:
            with self.subTest(claim=claim, quote=quote):
                self.assertEqual(bg.claim_gate(ev(claim, quote, file), c), outcome)

    def test_no_wording_of_an_unterminated_copy_or_another_buffer_is_clamped(self):
        lines = [("strncpy(dst, src, sizeof(dst) - 1);", "dst lacks a terminator after strncpy, strlen runs past the end"),
                 ("strncpy(dst, src, sizeof(dst) - 1);", "dst has no trailing NUL after strncpy and strlen overruns"),
                 ("strncpy(dst, src, sizeof(dst) - 1);", "dst ist nicht terminiert and strlen reads past the end"),
                 ("snprintf(dst, sizeof(dst), \"%s\", src);", "sizeof(dst) is the pointer size: snprintf overflows dst"),
                 ("strlcpy(dst, src, sizeof(dst));", "src is not terminated, so strlcpy reads past the end of src"),
                 ("snprintf(buf, sizeof(buf), \"%s\", name);", "snprintf with %s over-reads name, which has no terminator"),
                 ("memcpy(dst, src, std::min(len, sizeof(dst)));", "memcpy reads past the end of src"),
                 ("memcpy(dst, src, std::min(len, sizeof(src)));", "memcpy overflows dst"),
                 ("int k = std::min(a, b); table[i] = k;", "the index i runs out of bounds of table"),
                 ("memcpy(dst, src, std::max(len, sizeof(dst))); bool clamp = f;", "memcpy overflows dst"),
                 ("if (!clamp) memcpy(dst, src, len);", "memcpy overflows dst"),
                 ("memcpy(dst, src, len); # clamp is done by the caller", "memcpy overflows dst"),
                 ("-- clamp happens in min(len, cap)", "memcpy overflows dst")]
        for quote, claim in lines:
            c = ctx(CHANGE_DIFF + added(COPY_PATH, quote))
            with self.subTest(claim=claim, quote=quote):
                self.assertIsNone(bg.claim_gate(ev(claim, quote, COPY_PATH), c))
        dead = "#if 0\nn = std::min(n, sizeof(dst));\n#endif"
        c = ctx(CHANGE_DIFF + added(COPY_PATH, dead + "\nmemcpy(dst, src, n);"))
        self.assertIsNone(bg.claim_gate(ev("memcpy overflows dst", dead, COPY_PATH), c))
        kept = "strlcpy(dst, src, sizeof(dst));"
        c = ctx(CHANGE_DIFF + added(COPY_PATH, kept))
        self.assertEqual(bg.claim_gate(ev("strncpy leaves dst unterminated and reads overrun", kept, COPY_PATH), c),
                         bg.CLAMPED)

    def test_a_removal_claim_must_quote_a_file_with_a_removed_line(self):
        c = ctx(CHANGE_DIFF + added(COPY_PATH, COPY))
        bounded = COPY.split("\n")[3]
        mine, other = (PATH, "other(n);"), (COPY_PATH, bounded)
        cases = [("the diff removes the check", mine, None),
                 ("the null check was removed", mine, None),
                 ("the diff no longer checks n", mine, None),
                 ("the diff removes keep", (PATH, "int keep = 1;"), None),
                 ("the diff removes the bound", other, bg.NOT_REMOVED),
                 ("the null check was removed", other, bg.NOT_REMOVED),
                 ("the diff no longer checks n", other, bg.NOT_REMOVED),
                 ("the destructor deletes items twice, a double free", other, None),
                 ("use after free: m_size is read after the Meter is deleted", other, None),
                 ("erase() removes the element the loop still reads", other, None),
                 ("this patch drops the return value of other(), so a failure goes unnoticed", other, None),
                 ("the change drops frames when the queue is full", other, None),
                 ("use after free: the node is read after it was removed from the list", other, None),
                 ("the element is no longer valid after erase(), a use after free", other, None)]
        for claim, (file, quote), outcome in cases:
            with self.subTest(claim=claim, file=file):
                self.assertEqual(bg.claim_gate(ev(claim, quote, file), c), outcome)


class VoteTests(unittest.TestCase):
    A, B = "self->m_seen = f->n;", "m_shown = 0;"

    def vote(self, first, others, vote=(2, 3)):
        c = ctx(gates=("vote",), vote=vote)
        return bg.vote_gate(first, c, others, c.sources, {}, frozenset())

    def test_a_blocker_stands_when_its_quote_recurs_in_m_of_k_replies(self):
        first = reply(quoted("a", self.A, PATH), quoted("b", self.B, PATH))
        out, demoted, skipped = self.vote(first, [reply(quoted("a again", self.A, PATH)),
                                                  REVIEWER_CLEAN])
        self.assertEqual((demoted, skipped), (1, None))
        self.assertEqual([b.split(";")[0] for b in out["blockers"]], ["claim: a"])
        self.assertEqual(out["questions"][-1].split(";")[0], "claim: b")

    def test_a_hedged_or_unquoted_recurrence_is_no_vote(self):
        first = reply(quoted("a", self.A, PATH))
        others = [reply(quoted("a might race", self.A, PATH)),
                  reply(quoted("a", "not in the diff at all", PATH))]
        self.assertEqual(self.vote(first, others)[1], 1)

    def test_a_failed_or_missing_sample_skips_the_vote(self):
        first = reply(quoted("a", self.A, PATH))
        for others in ([{"verdict": "PARSE_FAILURE"}, REVIEWER_CLEAN], [REVIEWER_CLEAN]):
            out, demoted, skipped = self.vote(first, others)
            self.assertEqual(demoted, 0)
            self.assertIn("failed or is missing", skipped)
            self.assertEqual(len(out["blockers"]), 1)


class SettingTests(unittest.TestCase):
    def test_the_settings_parse(self):
        self.assertEqual(bg.enabled_gates(""), ("thread", "claim"))
        self.assertEqual(bg.enabled_gates("none"), ())
        self.assertEqual(bg.enabled_gates("vote, thread"), ("thread", "vote"))
        self.assertEqual(bg.enabled_gates("all"), bg.ALL_GATES)
        self.assertEqual(bg.vote_rule("3/7"), (3, 7))
        for bad in ("", "8/5", "0/5", "x"):
            self.assertEqual(bg.vote_rule(bad), (2, 5))

    def test_post_image_applies_hunks_and_refuses_a_missing_context(self):
        diff = "--- a/f.c\n+++ b/f.c\n@@ -2,1 +2,1 @@\n-b\n+B\n"
        self.assertEqual(post_image("a\nb\nc", hunks(diff)), "a\nB\nc")
        self.assertIsNone(post_image("a\nc", hunks(diff)))
        base = "void gui() {\n    work();\n}\nvoid worker() {\n    work();\n}"
        after = "void gui() {\n    work();\n}\nvoid worker() {\n    work();\n    m_x = 1;\n}"
        head = "--- a/f.cpp\n+++ b/f.cpp\n"
        context = "     work();\n+    m_x = 1;\n }\n"
        cases = [("an insertion with no context", "@@ -5,0 +6 @@\n+    m_x = 1;\n", after),
                 ("context that also stands earlier", "@@ -5,2 +5,3 @@\n" + context, after),
                 ("a header off its lines, which match once",
                  "@@ -4,2 +4,3 @@\n void worker() {\n     work();\n+    m_x = 1;\n", after),
                 ("a header off its lines, which match twice", "@@ -9,2 +9,3 @@\n" + context, None),
                 ("no header and lines that match twice", context, None),
                 ("an insertion past the end", "@@ -9,0 +10 @@\n+    m_x = 1;\n", None)]
        for name, body, want in cases:
            with self.subTest(name):
                self.assertEqual(post_image(base, hunks(head + body)), want)
        ten = "".join(f"line{i}\n" for i in range(1, 11))
        for name, body, want in (("an insertion after the last line", "@@ -10,0 +11 @@\n+x\n", ten + "x\n"),
                                 ("an insertion after a line past the final newline", "@@ -11,0 +12 @@\n+x\n", None),
                                 ("blank context past the final newline", "@@ -11 +11,2 @@\n \n+x\n", None),
                                 ("blank context only the final newline matches", "@@ -40 +40,2 @@\n \n+x\n", None)):
            with self.subTest(name):
                self.assertEqual(post_image(ten, hunks(head + body)), want)
        diff = added("f.cpp", "int a;\nint b;\n")
        self.assertEqual([h.old_start for h in hunks(diff)], [1])
        self.assertEqual(post_image("", hunks(diff)), "int a;\nint b;")
        for start, files in ((5, {"f.cpp": after}), (9, {})):
            c = bg.gate_context(f"index 1111111..2222222\n{head}@@ -{start},0 +{start + 1} @@\n+    m_x = 1;\n",
                                {}, lambda path, blob: base, bg.ALL_GATES)
            self.assertEqual(c.files, files)

    def test_demoted_tail_leaves_gate_and_hosted_demotions_out(self):
        counts = {"evidence_demotions": {"reviewer_demoted": 1},
                  "gate_demotions": {"reviewer_demoted": 1},
                  "hedge_demotions": {"reviewer_demoted": 1}}
        hosted = {"rows": [{"blocker": "kept", "demoted": False},
                           {"blocker": "refuted", "demoted": True},
                           {"blocker": "unclear", "demoted": True}]}
        for name, tail, extra in (
                ("gates only", [], {}),
                ("a hosted-check tail", ["refuted", "unclear"], {"hosted_check": hosted})):
            with self.subTest(name):
                entry = {"reviewer": {"questions": ["q", "unquoted", "gated", "hedged"] + tail},
                         **counts, **extra}
                self.assertEqual(demoted_tail(entry), (["unquoted"], ["hedged"]))


class DebateGateTests(NoSleep):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def first_round(self, env, *replies):
        with mock.patch.dict(os.environ, env), fake_ollama(*replies) as post:
            result = debate.run_round1_review("p", BRIDGE_DIFF, "")
        rec = json.loads(Path(result["record_path"]).read_text(encoding="utf-8"))
        return rec["outputs"]["round_history"][0], post.call_count

    def test_thread_and_claim_are_on_by_default_and_a_round_records_what_they_demote(self):
        race = {**REVIEWER_CLEAN, "blockers": [quoted("Data race on m_shown", "m_shown = 0;", PATH)]}
        off, _ = self.first_round({bg.GATES_ENV: "none"}, race)
        self.assertNotIn("gate_demotions", off)
        self.assertEqual(len(off["reviewer"]["blockers"]), 1)
        on, calls = self.first_round({bg.GATES_ENV: ""}, race)
        self.assertEqual(calls, 1)
        self.assertEqual(on["reviewer"]["blockers"], [])
        self.assertEqual(on["gate_demotions"], {"reviewer_demoted": 1, "gates": ["thread", "claim"],
                                                "files_read": 1, "reasons": ["thread"]})

    def test_the_vote_samples_the_reviewer_k_minus_one_more_times(self):
        a = quoted("m_seen is written without a check", "self->m_seen = f->n;", PATH)
        b = quoted("m_shown is reset", "m_shown = 0;", PATH)
        first = {**REVIEWER_CLEAN, "blockers": [a, b]}
        again = {**REVIEWER_CLEAN, "blockers": [a]}
        entry, calls = self.first_round({bg.GATES_ENV: "vote", bg.VOTE_ENV: "2/3"},
                                        first, again, REVIEWER_CLEAN)
        self.assertEqual(calls, 3)
        self.assertEqual(len(entry["telemetry"]["reviewer_vote"]), 2)
        self.assertEqual(entry["gate_demotions"]["reasons"], ["vote"])
        self.assertEqual(entry["gate_demotions"]["vote"], [2, 3])
        self.assertEqual([x.split(";")[0] for x in entry["reviewer"]["blockers"]],
                         ["claim: m_seen is written without a check"])

    def test_a_project_run_reads_base_blobs_from_the_project_clone(self):
        root = Path(self._tmp.name) / "proj"
        (root / "app").mkdir(parents=True)
        (root / "app" / "bridge.cpp").write_text(BRIDGE, encoding="utf-8", newline="")
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "base"]):
            subprocess.run(git + args, check=True, capture_output=True)
        (root / "app" / "bridge.cpp").write_text(BRIDGE.replace("m_shown = 0;", "m_shown = 1;"),
                                                 encoding="utf-8", newline="")
        diff = subprocess.run(git + ["diff"], check=True, capture_output=True,
                              encoding="utf-8").stdout
        projects = Path(self._tmp.name) / "projects.json"
        projects.write_text(json.dumps({"projects": {"demo": {"root": "proj"}}}), encoding="utf-8")
        race = {**REVIEWER_CLEAN, "blockers": [quoted("Data race on m_shown", "m_shown = 1;", PATH)]}
        env = {bg.GATES_ENV: "", "LLMORCH_PROJECTS_FILE": str(projects)}
        with mock.patch.dict(os.environ, env):
            os.environ.pop(bg.REPO_ENV, None)
            os.environ.pop(bg.PACK_FACTS_REPO_ENV, None)
            profile = orchestrator.project_profile("demo")
            self.assertEqual(profile_of(types.SimpleNamespace(projects_file=projects), "demo").repo,
                             root.resolve())
            runs = {}
            for name, chosen, facts_repo in (("project", profile, ""), ("none", None, ""),
                                             ("pack facts repo", None, str(root))):
                with fake_ollama(race), mock.patch.dict(os.environ, {bg.PACK_FACTS_REPO_ENV: facts_repo}):
                    result = debate.run_round1_review("p", diff, "", profile=chosen)
                rec = json.loads(Path(result["record_path"]).read_text(encoding="utf-8"))
                runs[name] = rec["outputs"]["round_history"][0]
        self.assertEqual(profile.repo, root.resolve())
        for name in ("project", "pack facts repo"):
            self.assertEqual(runs[name]["gate_demotions"]["files_read"], 1, name)
            self.assertEqual(runs[name]["gate_demotions"]["reasons"], ["thread"], name)
        self.assertEqual(runs["none"]["gate_demotions"]["files_read"], 0)
        self.assertEqual(len(runs["none"]["reviewer"]["blockers"]), 1)


if __name__ == "__main__":
    unittest.main()
