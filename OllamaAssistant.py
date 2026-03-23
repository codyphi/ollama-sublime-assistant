import sublime
import sublime_plugin
import urllib.request
import json
import threading
import os

# ── Config ──────────────────────────────────────────────────────────────────────
OLLAMA_URL   = "http://localhost:11434/api/chat"
MODEL        = "qwen2.5-coder:7b"   # ← must match `ollama list` exactly
HISTORY_FILE = os.path.join(
    sublime.packages_path(), "User", "ollama_chat_history.json"
)

# ── Global history ───────────────────────────────────────────────────────────────
_chat_history = []
_history_lock = threading.Lock()

# ── Active worker tracker ────────────────────────────────────────────────────────
_active_worker      = None
_active_worker_lock = threading.Lock()


def load_history():
    global _chat_history
    try:
        if os.path.exists(HISTORY_FILE):
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                _chat_history = json.load(f)
            print(f"[Ollama] Loaded {len(_chat_history)} messages from history")
    except Exception as ex:
        print(f"[Ollama] Failed to load history: {ex}")
        _chat_history = []


def save_history():
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(_chat_history, f, ensure_ascii=False, indent=2)
    except Exception as ex:
        print(f"[Ollama] Failed to save history: {ex}")


load_history()
print("[Ollama] Plugin loaded ✓")


# ── Helpers ──────────────────────────────────────────────────────────────────────

def show_status(msg):
    sublime.set_timeout(lambda: sublime.status_message(msg), 0)


def get_active_view(window):
    view = window.active_view()
    if view:
        print(f"[Ollama] Active view: {view.file_name() or 'untitled'} id={view.id()}")
    else:
        print("[Ollama] ERROR: No active view found")
    return view


# ── Low-level text commands (always run on main thread) ──────────────────────────

class OllamaReplaceRegionCommand(sublime_plugin.TextCommand):
    def run(self, edit, region, text):
        self.view.replace(edit, sublime.Region(region[0], region[1]), text)


class OllamaInsertAtCommand(sublime_plugin.TextCommand):
    def run(self, edit, point, text):
        self.view.insert(edit, point, text)


# ── Worker ───────────────────────────────────────────────────────────────────────
#
# Producer/consumer design:
#   - Background thread streams tokens from Ollama → appends to self._tokens
#   - Main thread pump (set_timeout every 30ms) drains self._tokens into the view
#   - A named hidden region acts as the moving insert anchor (Sublime slides it
#     forward automatically as text is inserted before it)

class OllamaInlineWorker(threading.Thread):

    def __init__(self, window, view, user_prompt, insert_point):
        super().__init__(daemon=True)
        self.window       = window
        self.view         = view
        self.user_prompt  = user_prompt
        self.insert_point = insert_point  # int: char offset in view
        self._tokens      = []            # shared token queue
        self._done        = False
        self._cancelled   = False
        self._error       = None
        self.marker_key   = f"ollama_{id(self)}"

        # Register as the currently active worker
        global _active_worker
        with _active_worker_lock:
            _active_worker = self

    # ── Cancellation ─────────────────────────────────────────────────────────

    def cancel(self):
        self._cancelled = True
        self._tokens.append("\n[⛔ Stopped]")
        self._done = True
        print("[Ollama] Worker cancelled by user")

    # ── Main-thread pump ──────────────────────────────────────────────────────

    def _pump(self):
        """Drain pending tokens into the view. Re-schedules itself until done."""
        tokens = self._tokens[:]
        self._tokens.clear()

        for token in tokens:
            regions = self.view.get_regions(self.marker_key)
            if not regions:
                return
            pt = regions[0].a
            self.view.run_command("ollama_insert_at", {"point": pt, "text": token})
            # Sublime automatically slides the marker forward as text is inserted

        if not self._done:
            sublime.set_timeout(self._pump, 30)
        else:
            self.view.erase_regions(self.marker_key)
            if self._error:
                show_status(f"Ollama: error — {self._error}")
            elif self._cancelled:
                show_status("Ollama: generation stopped")
            else:
                show_status("Ollama: done ✓")
            print(f"[Ollama] Pump finished. cancelled={self._cancelled} error={self._error}")

    def _start_pump(self):
        """Called on main thread: plant anchor marker, insert opening newline, start pump."""
        line_end = self.view.line(sublime.Region(self.insert_point)).b
        # Plant zero-width anchor at end of current line
        self.view.add_regions(
            self.marker_key,
            [sublime.Region(line_end, line_end)],
            scope="",
            flags=sublime.HIDDEN
        )
        # Opening newline so response starts on a new line
        self.view.run_command("ollama_insert_at", {"point": line_end, "text": "\n"})
        sublime.set_timeout(self._pump, 50)

    # ── Background thread ─────────────────────────────────────────────────────

    def run(self):
        print(f"[Ollama] Worker started | prompt: {self.user_prompt[:80]!r}")

        # 1. Add user message to history
        with _history_lock:
            _chat_history.append({"role": "user", "content": self.user_prompt})
            messages_snap = list(_chat_history)

        show_status("Ollama: thinking…")

        # 2. Plant marker + start pump on main thread
        sublime.set_timeout(self._start_pump, 0)

        # 3. Build request
        payload_dict = {
            "model": MODEL,
            "messages": messages_snap,
            "stream": True,
            "options": {
                "num_predict": 2048,
                "temperature": 0.7
            }
        }

        print(f"[Ollama] POST {OLLAMA_URL} model={MODEL}")
        print(f"[Ollama] Sending {len(messages_snap)} message(s) in context")

        payload = json.dumps(payload_dict).encode()
        req = urllib.request.Request(
            OLLAMA_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST"
        )

        full_response = []

        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                print("[Ollama] Connection open, streaming…")
                for raw_line in resp:
                    if self._cancelled:
                        print("[Ollama] Cancelled mid-stream")
                        break
                    line = raw_line.decode("utf-8").strip()
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                        token = chunk.get("message", {}).get("content", "")
                        if token:
                            full_response.append(token)
                            self._tokens.append(token)
                        if chunk.get("done"):
                            total = sum(len(t) for t in full_response)
                            print(f"[Ollama] Stream done. Total chars: {total}")
                            break
                    except json.JSONDecodeError as je:
                        print(f"[Ollama] JSON error: {je}")

        except urllib.error.HTTPError as e:
            body = e.read().decode()
            self._error = f"HTTP {e.code}: {e.reason}"
            print(f"[Ollama] {self._error} | body: {body}")
            self._tokens.append(f"\n[{self._error}]")
            with _history_lock:
                if _chat_history and _chat_history[-1]["role"] == "user":
                    _chat_history.pop()

        except Exception as ex:
            self._error = str(ex)
            print(f"[Ollama] Exception: {self._error}")
            self._tokens.append(f"\n[Ollama error: {self._error}]")
            with _history_lock:
                if _chat_history and _chat_history[-1]["role"] == "user":
                    _chat_history.pop()

        finally:
            # Save to history only if completed normally
            if not self._cancelled and not self._error and full_response:
                assistant_text = "".join(full_response)
                with _history_lock:
                    _chat_history.append({"role": "assistant", "content": assistant_text})
                save_history()

            # Deregister active worker
            global _active_worker
            with _active_worker_lock:
                if _active_worker is self:
                    _active_worker = None

            self._done = True  # signal pump to stop rescheduling


# ── Commands ──────────────────────────────────────────────────────────────────────

class OllamaChatCommand(sublime_plugin.WindowCommand):
    """Ctrl+Shift+O — free prompt, inserts response at cursor"""
    def run(self):
        print("[Ollama] OllamaChatCommand triggered")
        view = get_active_view(self.window)
        if not view:
            sublime.error_message("Ollama: no active file open")
            return
        self._view = view
        self.window.show_input_panel("Ask Ollama:", "", self.on_done, None, None)

    def on_done(self, prompt):
        if not prompt.strip():
            return
        sel   = self._view.sel()[0]
        point = self._view.line(sel.b).b
        print(f"[Ollama] Free prompt: {prompt!r} | insert at char {point}")
        OllamaInlineWorker(self.window, self._view, prompt.strip(), point).start()


class OllamaChatAskSelectionCommand(sublime_plugin.TextCommand):
    """Ctrl+Shift+A — use selected text as prompt"""
    def run(self, edit):
        print("[Ollama] AskSelection triggered")
        sel  = self.view.sel()[0]
        text = self.view.substr(sel).strip()
        if not text:
            sublime.status_message("Ollama: select some text first")
            return
        point = self.view.line(sel.b).b
        OllamaInlineWorker(self.view.window(), self.view, text, point).start()


class OllamaChatExplainCommand(sublime_plugin.TextCommand):
    """Ctrl+Shift+E — explain selected code, insert below"""
    def run(self, edit):
        print("[Ollama] Explain triggered")
        sel  = self.view.sel()[0]
        code = self.view.substr(sel).strip()
        if not code:
            sublime.status_message("Ollama: select some code first")
            return
        syntax = self.view.syntax()
        lang   = syntax.name if syntax else "code"
        prompt = (
            f"Explain the following {lang} code concisely. "
            f"Format your answer as a comment block.\n\n```\n{code}\n```"
        )
        point = self.view.line(sel.b).b
        OllamaInlineWorker(self.view.window(), self.view, prompt, point).start()


class OllamaChatRefactorCommand(sublime_plugin.TextCommand):
    """Ctrl+Shift+R — refactor selection, insert below"""
    def run(self, edit):
        print("[Ollama] Refactor triggered")
        sel  = self.view.sel()[0]
        code = self.view.substr(sel).strip()
        if not code:
            sublime.status_message("Ollama: select code to refactor")
            return
        syntax = self.view.syntax()
        lang   = syntax.name if syntax else "code"
        prompt = (
            f"Refactor the following {lang} code for clarity and best practices. "
            f"Return ONLY the refactored code with no explanation and no markdown fences.\n\n{code}"
        )
        point = self.view.line(sel.b).b
        OllamaInlineWorker(self.view.window(), self.view, prompt, point).start()


class OllamaChatFixCommand(sublime_plugin.TextCommand):
    """Ctrl+Shift+F — fix bugs in selection, insert below"""
    def run(self, edit):
        print("[Ollama] Fix triggered")
        sel  = self.view.sel()[0]
        code = self.view.substr(sel).strip()
        if not code:
            sublime.status_message("Ollama: select code to fix")
            return
        syntax = self.view.syntax()
        lang   = syntax.name if syntax else "code"
        prompt = (
            f"Fix any bugs in the following {lang} code. "
            f"Return ONLY the corrected code with no explanation and no markdown fences.\n\n{code}"
        )
        point = self.view.line(sel.b).b
        OllamaInlineWorker(self.view.window(), self.view, prompt, point).start()


class OllamaChatStopCommand(sublime_plugin.WindowCommand):
    """Ctrl+Shift+. — stop the current generation"""
    def run(self):
        global _active_worker
        with _active_worker_lock:
            worker = _active_worker
        if worker and not worker._done:
            worker.cancel()
        else:
            show_status("Ollama: nothing is running")

    def is_enabled(self):
        """Greys out in command palette when nothing is running."""
        with _active_worker_lock:
            return _active_worker is not None and not _active_worker._done


class OllamaChatClearCommand(sublime_plugin.WindowCommand):
    """Clear full conversation history"""
    def run(self):
        global _chat_history
        with _history_lock:
            _chat_history = []
        save_history()
        show_status("Ollama: history cleared")
        print("[Ollama] History cleared")
