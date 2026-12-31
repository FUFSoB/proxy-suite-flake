"""proxy-tui: an interactive front end to proxy-ctl.

What it shows and does lives in proxy_model, shared with proxy-suite-gui; this is the drawing.
"""

import faulthandler
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import traceback
from dataclasses import replace

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.markup import escape
from textual.message import Message
from textual.coordinate import Coordinate
from textual.screen import ModalScreen, Screen
from textual.suggester import Suggester
from textual.theme import Theme
from textual.widgets import Collapsible, DataTable, Input, Label, OptionList, RichLog, Select, Static, TabbedContent, TabPane, TextArea
from textual.widgets.option_list import Option

import proxy_model as model
from proxy_model import STATE_ICONS, TABS, ctl, filter_rows, _natural, _read_states, _safe

REFRESH_SECONDS = 3
STATUS_STYLES = {"ok": "b ansi_green", "warn": "b ansi_yellow", "bad": "b ansi_red", "": "b"}


def status_text(states):
    return ["[b ansi_cyan]proxy-suite[/]", *(
        f"[dim]{escape(label)}[/][{STATUS_STYLES[style]}]{escape(value)}[/]" for label, value, style in model.status_items(states)
    )]


def pack(items, width, gap="   "):
    """Status items joined into lines no wider than width; an item never splits across lines."""
    lines = []
    for item in items:
        if lines and Content.from_markup(lines[-1] + gap + item).cell_length <= width:
            lines[-1] += gap + item
        else:
            lines.append(item)
    return "\n".join(lines)


GLOBAL_KEYS = [
    ("enter", "actions for the selected row; a click opens them too"),
    ("← → ⇥", "switch tab; 1-9 jump to one"),
    ("/", "filter the rows, e.g. list:learned; esc clears"),
    ("click", "a column heading sorts by it, again reverses, a third time unsorts"),
    ("paste", "a link in the clipboard is added to this tab"),
    ("w", "how is a domain routed"),
    ("shift+l", "follow all logs"),
    ("o", "output of the last command"),
    ("!", "retry what just failed with sudo"),
    ("#", "switch to root: proxy-tui again under sudo"),
    ("r", "refresh now"),
    ("?", "keys"),
    ("q", "quit"),
]


def trace_path():
    """Where a stuck TUI's stacks go: kill -USR1 writes them, and a failed load or display adds its traceback."""
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), f"proxy-tui-{os.getuid()}.trace")


def open_trace():
    try:
        # Nonblocking: a fifo planted there does not hang the open.
        fd = os.open(trace_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        st = os.fstat(fd)
        # Someone else's file in a shared /tmp, or a hard link to one of ours (root's under sudo).
        if st.st_uid != os.getuid() or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            os.close(fd)
            return None
        return os.fdopen(fd, "a", buffering=1)
    except OSError:
        return None


def log_trace(what):
    if trace := open_trace():
        with trace:
            trace.write(f"--- {what}\n{traceback.format_exc()}\n")

KEY_LINE = [("menu", "⏎", "actions"), ("filter", "/", "filter"), ("help", "?", "keys"), ("quit", "q", "quit")]
FEEDBACK_SECONDS = 10

# Terminal colors only, so the terminal's own background and palette show through, light or dark.
# Cyan is what you can press or click; green, yellow and red say how things are, and only where that matters.
THEME = Theme(
    name="proxy-tui",
    ansi=True,
    primary="ansi_cyan",
    secondary="ansi_cyan",
    accent="ansi_cyan",
    warning="ansi_yellow",
    error="ansi_red",
    success="ansi_green",
    foreground="ansi_default",
    background="ansi_default",
    surface="ansi_default",
    panel="ansi_default",
    boost="ansi_default",
    variables={
        # The cursor reverses the row: readable on any background, and the same with or without focus.
        **{f"block-cursor{blur}-{part}": "ansi_default" for blur in ("", "-blurred") for part in ("foreground", "background")},
        "block-cursor-text-style": "reverse",
        "block-cursor-blurred-text-style": "reverse",
        "ansi-background": "ansi_black",
        "ansi-foreground": "ansi_white",
        "block-hover-background": "ansi_bright_black",
        # Links (key hints) read as text, and hovering one lights it up the way hovering a row does.
        "link-color": "ansi_default",
        "link-background": "ansi_default",
        "link-style": "none",
        "link-color-hover": "ansi_default",
        "link-background-hover": "ansi_bright_black",
        "link-style-hover": "bold not dim",
        "border": "ansi_cyan",
        "border-blurred": "ansi_bright_black",
        "input-cursor-background": "ansi_default",
        "input-cursor-foreground": "ansi_default",
        "input-cursor-text-style": "reverse",
        "input-selection-background": "ansi_bright_black",
        "scrollbar": "ansi_bright_black",
        "scrollbar-hover": "ansi_white",
        "scrollbar-active": "ansi_cyan",
        "scrollbar-background": "ansi_default",
        "scrollbar-corner-color": "ansi_default",
    },
)
ACCENT = "bold cyan"

STATE_STYLES = {"active": "green", "inactive": "dim", "failed": "bold red", "activating": "yellow", "deactivating": "yellow", "reloading": "yellow"}
CELL_STYLES = {
    "ok": "green",
    "bad": "red",
    "★": "bold yellow",
    "▸": "bold green",
    "●": "bold green",
    "runtime": "cyan",
    "pinned": "cyan",
    "excluded": "dim",
    "✕": "dim",
    "disabled": "dim",
    "queued": "yellow",
}


def printable(text):
    """Control characters shown, not obeyed: rows carry what subscriptions and the userControl group wrote."""
    return ctl._UNPRINTABLE.sub(lambda m: f"\\x{ord(m.group()):02x}", text)


_SGR = re.compile(r"(\x1b\[[0-9;]*m)")


def printable_ansi(text):
    """printable, but colors kept: Text.from_ansi drops only the escapes it knows."""
    return "".join(part if i % 2 else printable(part) for i, part in enumerate(_SGR.split(text)))


def cell(name, value):
    value = "" if value is None else printable(str(value))
    if name == "state":
        return Text(f"{STATE_ICONS.get(value, '?')} {value}", style=STATE_STYLES.get(value, ""))
    return Text(value, style=CELL_STYLES.get(value, ""))


def outbound_latencies(lines):
    # CLI rows finish out of order; use header offsets so tags may contain spaces.
    lines = iter(lines)
    for header in lines:
        if re.fullmatch(r"  TAG +(?:PING(?: +DELAY)?|DELAY|LATENCY) *", header):
            break
    else:
        return
    first, last = header.split()[1], header.split()[-1]
    start, end = header.index(first), header.index(last)
    for line in lines:
        if not line.startswith("  ") or not line[:start].endswith("  "):
            continue
        tag = line[2:start].rstrip()
        values = re.sub(r"\s+\d+/\d+$", "", line).rstrip()
        value = values[end:].strip()
        if first == "PING" and (last == "PING" or value == "-"):
            ping = values[start:end].strip() if end != start else value
            value = f"ping {ping}" if ping and ping != "-" else "-"
        if tag and value:
            yield tag, value


def table_cell(name, value):
    if name == "matches" and value and len(value) > 80:
        value = value[:79] + "…"
    return cell(name, value)


def detail(tab, row, actions):
    """The selected row in full, and what can be done with it: beside or below the table when there is room."""
    text = Text()
    if row:
        for name, heading in tab.columns:
            if heading and (value := row.get(name)) not in (None, ""):
                text.append(f"{heading:<11}", style="dim")
                text.append_text(cell(name, value))
                text.append("\n")
        text.append("\n")
    text.append("Actions\n" if actions else "No actions here.\n", style="bold")
    for a in actions:
        text.append(f"  {model.display_key(a.key):<8}", style=ACCENT)
        text.append(f"{a.label}\n")
    return text


def _update(widget, content):
    # Only a change repaints: the refresh tick rewrites everything every few seconds.
    if widget.content != content:
        widget.update(content)


# --- dialogs ------------------------------------------------------------------


class Dialog(ModalScreen):
    def on_click(self, event):
        if event.widget is self:  # the backdrop around the dialog
            self.dismiss()


def hint(*parts):
    """A dialog's key hint; a (text, action) part is also clickable."""
    return Label(
        " · ".join(p if isinstance(p, str) else f"[@click=screen.{p[1]}]{p[0]}[/]" for p in parts), classes="dialog-hint"
    )


class Prompt(Dialog):
    BINDINGS = [Binding("escape", "dismiss", "cancel")]

    def __init__(self, title, placeholder, value=""):
        super().__init__()
        self.heading, self.placeholder, self.value = title, placeholder, value

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.heading, classes="dialog-title")
            yield Input(self.value, placeholder=self.placeholder)
            yield hint(("enter run", "submit"), ("esc cancel", "dismiss"))

    def on_input_submitted(self, event):
        self.dismiss(event.value.strip())

    def action_submit(self):
        self.dismiss(self.query_one(Input).value.strip())


class Completer(Suggester):
    """A field's choices, completing what is typed (its last word, in a list field's box); → takes it.
    taken: () -> values already in the list, not offered again."""

    def __init__(self, choices, words=False, taken=lambda: ()):
        super().__init__(use_cache=False, case_sensitive=True)
        self.choices, self.words, self.taken = list(choices), words, taken

    async def get_suggestion(self, value):
        last = value.rsplit(" ", 1)[-1] if self.words else value
        if not last:
            return None
        head = value[: len(value) - len(last)]
        taken = {*(value.split() if self.words else ()), *self.taken()}
        return next((head + c for c in self.choices if c.lower().startswith(last.lower()) and c != last and c not in taken), None)


def _listing(choices, limit=6):
    """A field's choices as its hint line lists them."""
    names = list(choices)
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


PLACEHOLDER_ROOM = 56  # of a hint, what a box shows before it cuts the rest


def placeholder(f):
    """(what the box shows while empty, what goes under it): a hint too long for the box goes
    under it, whole, and the box keeps its example."""
    if len(f.hint) <= PLACEHOLDER_ROOM:
        return f.hint, ""
    return model.field_example(f), f.hint


ITEM_LOOKS = {"kept": ("  ", ""), "added": ("+ ", "green"), "removed": ("− ", "red strike dim")}


class Items(Vertical):
    """A list field: a box to type a value into (enter adds it; a paste of several adds each), and
    under it the list, a value per line. Enter or a click on one takes it out, or puts back one
    that was there. Editing what a row holds, what changes is marked: + added, − taken out."""

    class Changed(Message):
        pass

    def __init__(self, f, values, was, choices, hint_text):
        super().__init__(id=f"field-{f.name}", classes="items")
        self.f, self.was, self.choices, self.hint_text = f, list(was), choices, hint_text
        self.removed = {v for v in self.was if v not in values}
        self.added = [v for v in values if v not in self.was]

    @property
    def value(self):
        listed = [v for v in self.was if v not in self.removed] + self.added
        # What is typed but not added yet counts too: tab or ctrl+s past it must not drop it.
        pending = model.items(self.query_one(Input).value) if self.is_mounted else []
        return listed + [v for v in pending if v not in listed]

    def compose(self) -> ComposeResult:
        shown, _ = placeholder(self.f)
        yield Input(placeholder=shown or "add one", suggester=Completer(self.choices, True, lambda: self.value) if self.choices else None)
        yield Choices(classes="item-list")
        if self.hint_text:
            yield Label(self.hint_text, classes="field-hint", markup=False)

    def on_mount(self):
        self.show()

    def focus(self, scroll_visible=True):
        self.query_one(Input).focus(scroll_visible)
        return self

    def show(self):
        rows = model.item_changes(self.was, self.value)
        listed = self.query_one(".item-list", Choices)
        at = listed.highlighted
        listed.clear_options()
        for value, state in rows:
            mark, style = ITEM_LOOKS[state if self.was else "kept"]
            listed.add_option(Option(Text.assemble((mark, style), (printable(value), style)), id=value))
        listed.display = bool(rows)
        if rows and at is not None:
            listed.highlighted = min(at, len(rows) - 1)
        self.post_message(self.Changed())

    # A highlight only while the list has focus: elsewhere it would read as a value picked.
    def on_descendant_focus(self, event):
        if isinstance(event.widget, Choices) and event.widget.highlighted is None and event.widget.option_count:
            event.widget.highlighted = 0

    def on_descendant_blur(self, event):
        if isinstance(event.widget, Choices):
            event.widget.highlighted = None

    def on_input_submitted(self, event):
        # Enter in an empty box is the form's: it runs.
        if not event.value.strip():
            return
        event.stop()
        typed = model.items(event.value)
        event.input.value = ""
        for v in typed:
            self.removed.discard(v)
            if v not in self.value:
                self.added.append(v)
        self.show()

    def on_input_changed(self, event):
        event.stop()
        self.post_message(self.Changed())

    def on_option_list_option_selected(self, event):
        event.stop()
        v = event.option.id
        if v in self.added:
            self.added.remove(v)
        else:
            self.removed.symmetric_difference_update({v})
        self.show()


def match_words(text):
    words = []
    for line in text.splitlines():
        # Regex quantifiers, literal spaces and URL paths can contain separators.
        if line.lstrip().lower().startswith("regexp:"):
            words.append(line.lstrip())
            continue
        for part in line.split():
            words.extend([part] if "://" in part or part.lower().startswith("regexp:") else part.split(","))
    return model.items(words)


class Form(Dialog):
    """What an action asks for, one box per field: tab moves on, enter runs once nothing is missing.
    Dismissed with {field: value}, or None."""

    # ctrl+s runs from anywhere: enter on a list field opens the list.
    BINDINGS = [Binding("escape", "dismiss", "cancel"), Binding("ctrl+s", "submit", "run", priority=True)]

    def __init__(self, title, action, row, remembered):
        super().__init__()
        self.heading, self.action, self.row = title, action, row
        self.choices = model.form_choices(action, row)
        self.current = model.form_current(action, row)
        self.values = model.form_start(action, row, remembered)
        self.tried = False  # enter pressed with something missing: what is, in red
        self.matches = any(f.items and f.name == "matches" for f in action.fields)
        self.invalid_values = None

    def compose(self) -> ComposeResult:
        fields = self.action.fields
        with Vertical(classes="dialog form match-form" if self.matches else "dialog form"):
            yield Label(printable(self.heading), classes="dialog-title", markup=False)
            # Not a tab stop of its own: tab goes field to field.
            with VerticalScroll(classes="fields", can_focus=False):
                for f in fields:
                    if not f.advanced:
                        yield from self.field(f)
                more = [f for f in fields if f.advanced]
                if more:
                    # Open from the start when something was typed there last time.
                    with Collapsible(title="More options", collapsed=not any(self.values.get(f.name) for f in more)):
                        for f in more:
                            yield from self.field(f)
            yield Static(classes="preview")
            if self.matches:
                yield hint("tab next", "enter newline in Matches", ("ctrl+s save", "submit"), ("esc cancel", "dismiss"))
            else:
                hints = ["tab next field", "→ completes"]
                if any(f.items for f in fields):
                    hints.append("enter adds to a list; on a value, takes it out")
                yield hint(*hints, ("enter/ctrl+s run", "submit"), ("esc cancel", "dismiss"))

    def field(self, f):
        """The label beside its box; under the box, what does not fit in it and what it can be."""
        value, choices = self.values.get(f.name, [] if f.items else ""), self.choices.get(f.name) or {}
        shown, below = placeholder(f)
        if choices and not f.fixed:
            listed = ("any of: " if f.items else "e.g. ") + _listing(choices)
            below = f"{below}\n{listed}" if below else listed
        with Horizontal(classes="field"):
            # An edit of what a row holds may well end empty: nothing to mark there.
            yield Label(Text.assemble((f.label, "bold"), ("\noptional" if f.optional and not f.current else "", "dim")), classes="field-label")
            with Vertical(classes="field-box"):
                if f.items and f.name == "matches":
                    yield TextArea("\n".join(value), id="field-matches", placeholder="example.org, full:api.example.org, 10.0.0.0/8")
                    yield Label("Paste lines, spaces or commas. Put each regexp: on its own line.", classes="field-hint")
                    return
                if f.items:
                    yield Items(f, model.items(value), self.current.get(f.name, []), choices, below)
                    return
                if f.fixed and choices:
                    options = [(Text.assemble(c, (f"  {d}", "dim")) if d else c, c) for c, d in choices.items()]
                    yield Select(options, prompt="default" if f.optional else "choose…", value=value if value in choices else Select.NULL, id=f"field-{f.name}")
                    yield Label(f.hint, classes="field-hint", markup=False)
                    return
                yield Input(
                    value,
                    placeholder=shown,
                    password=f.secret,
                    type="integer" if f.number else "text",
                    suggester=Completer(choices) if choices else None,
                    id=f"field-{f.name}",
                )
                if below:
                    yield Label(below, classes="field-hint", markup=False)

    def on_mount(self):
        self.show_preview()

    def read(self):
        values = {}
        for f in self.action.fields:
            widget = self.query_one(f"#field-{f.name}")
            if isinstance(widget, TextArea):
                values[f.name] = match_words(widget.text)
            elif isinstance(widget, Items):
                values[f.name] = widget.value
            else:
                values[f.name] = "" if isinstance(widget, Select) and widget.is_blank() else str(widget.value)
        return values

    def problems(self, values):
        return model.form_problems(self.action, values, self.row, self.choices, self.current)

    def show_preview(self):
        """The command the form runs, credentials blanked, or what it still needs: red once enter found it missing."""
        values = self.read()
        if values == self.invalid_values:
            return
        self.invalid_values = None
        problems = [why for _, why in self.problems(values)]
        try:
            if problems:
                raise ValueError("; ".join(problems))
            argv, stdin = model.form_argv(self.action, self.row, values, self.app.states, self.choices, self.current)
            command = model.shown(argv, stdin=stdin)
            if self.matches:
                count = len(values["matches"])
                if not count:
                    command = "Clear all matches? The rule will match nothing."
                elif len(command) > 76:
                    name = values.get("name") or values.get("target") or self.row["name"]
                    command = f"{count} matches · {name} → {values.get('target') or self.row['target']}"
            text = Text(printable(command), style="dim")
        except (ValueError, IndexError) as e:  # what is missing, or an unbalanced quote
            text = Text(f"✗ {e}", style="red" if self.tried else "dim")
        _update(self.query_one(".preview", Static), text)

    def on_text_area_changed(self, _):
        self.show_preview()

    def on_input_changed(self, _):
        self.show_preview()

    def on_select_changed(self, _):
        self.show_preview()

    def on_items_changed(self, _):
        if self.is_mounted:
            self.show_preview()

    def on_input_submitted(self, event):
        event.stop()
        self.action_submit()

    def action_submit(self):
        values = self.read()
        self.tried = True
        problem = next(self.problems(values), None)
        if problem:
            # To the first field that needs something, out of More options if it is in there.
            widget = self.query_one(f"#field-{problem[0]}")
            for collapsible in widget.ancestors:
                if isinstance(collapsible, Collapsible):
                    collapsible.collapsed = False
            widget.focus()
            self.show_preview()
            return
        try:
            argv, _ = model.form_argv(self.action, self.row, values, self.app.states, self.choices, self.current)
        except (ValueError, IndexError):
            self.show_preview()  # says why
            return
        if argv[:2] == ["proxy", "rules"]:
            field, prefix = "priority", ""
            try:
                if values.get("priority"):
                    ctl._rule_parse_priority(values["priority"])
                if values.get("target"):
                    field = "target"
                    ctl._rule_check_target(values["target"].strip())
                if values.get("name", "").strip() and not ctl._rule_name_ok(values["name"].strip()):
                    field = "name"
                    raise ValueError("Name: use up to 64 letters, digits, dots, dashes or underscores")
                field = "matches"
                existing = set(self.current.get(field, []))
                for i, word in enumerate(values.get(field, []), 1):
                    if word not in existing:
                        prefix = f"Match {i}: "
                        if word in ("--name", "--priority"):
                            raise ValueError(f"Not a match: {word}")
                        ctl._rule_match(word)
            except (SystemExit, ValueError) as error:
                self.invalid_values = values
                self.query_one(f"#field-{field}").focus()
                _update(self.query_one(".preview", Static), Text(prefix + printable(str(error)), style="red"))
                return
        if self.matches and not values["matches"]:
            self.app.push_screen(Confirm(f"Clear all matches from {self.row['name']}?"), lambda ok: ok and self.dismiss(values))
        else:
            self.dismiss(values)


class Confirm(Dialog):
    BINDINGS = [Binding("y,enter", "dismiss(True)", "yes"), Binding("n,escape", "dismiss(False)", "no")]

    def __init__(self, command):
        super().__init__()
        self.command = command

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label("Run this?", classes="dialog-title")
            yield Label(printable(self.command), markup=False)
            yield hint(("y/enter run", "dismiss(True)"), ("n/esc cancel", "dismiss(False)"))


class Choices(OptionList):
    def watch__mouse_hovering_over(self, index):
        # One cursor for mouse and keys: otherwise the highlighted option looks the same hovered or not.
        if index is not None:
            self.highlighted = index


class Menu(Dialog):
    """The selected row's actions, picked with the arrows."""

    BINDINGS = [Binding("escape,q", "dismiss", "close")]

    def __init__(self, title, actions):
        super().__init__()
        self.heading, self.actions = title, actions

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog menu"):
            yield Label(printable(self.heading), classes="dialog-title", markup=False)
            yield Choices(
                *(Option(Text.assemble((f"{model.display_key(a.key):<8}", ACCENT), a.label), id=str(i)) for i, a in enumerate(self.actions))
            )
            yield hint("↑↓ or click to choose", ("esc close", "dismiss"))

    def on_option_list_option_selected(self, event):
        self.dismiss(self.actions[int(event.option.id)])


class Pick(Dialog):
    """A tab's selector: its options, the current one first in focus, picked with the arrows."""

    BINDINGS = [Binding("escape,q", "dismiss", "close")]

    def __init__(self, title, options, current):
        super().__init__()
        self.heading, self.options, self.current = title, options, current

    def compose(self) -> ComposeResult:
        values = [v for v, _ in self.options]
        with Vertical(classes="dialog menu"):
            yield Label(printable(self.heading), classes="dialog-title", markup=False)
            choices = Choices(*(Option(f"{'●' if v == self.current else '○'} {label}", id=str(i)) for i, (v, label) in enumerate(self.options)))
            if self.current in values:
                choices.highlighted = values.index(self.current)
            yield choices
            yield hint("↑↓ or click to choose", ("esc close", "dismiss"))

    def on_option_list_option_selected(self, event):
        self.dismiss(self.options[int(event.option.id)][0])


class Output(Dialog):
    BINDINGS = [Binding("escape,q", "dismiss", "close"), Binding("c", "copy", "copy"), Binding("exclamation_mark", "retry_root", "retry as root")]

    def __init__(self, title, text=None, wrap=True, retry=False):
        super().__init__()
        self.heading, self.initial, self.wrap, self.retry = title, text, wrap, retry
        self.proc = None  # the streaming command, stopped when the dialog closes
        self.text = []  # plain lines, for copying

    def hints(self):
        retry = [("! retry as root", "retry_root")] if self.retry else []
        return hint(*retry, ("c copy", "copy"), ("esc close", "dismiss"))

    def offer_retry(self):
        """The run failed where root could do it: ! and a click on the hint run it again under sudo."""
        self.retry = True
        if self.is_attached:
            self.query_one(".dialog-hint").remove()
            self.query_one(".dialog").mount(self.hints())

    def check_action(self, action, parameters):
        return self.retry if action == "retry_root" else True

    def action_retry_root(self):
        self.dismiss()
        self.app.action_retry_root()

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog output"):
            yield Label(printable(self.heading), classes="dialog-title", markup=False)
            # Follow a streaming command; show finished text from its top.
            log = RichLog(wrap=self.wrap, min_width=1, markup=False, auto_scroll=self.initial is None)
            if self.initial is not None:
                text = self.initial if isinstance(self.initial, Text) else Text.from_ansi(printable_ansi(self.initial))
                self.text.append(text.plain)
                log.write(text)
            yield log
            yield self.hints()

    def write(self, line):
        if self.is_attached:
            text = Text.from_ansi(printable_ansi(line))
            self.text.append(text.plain)
            self.query_one(RichLog).write(text)

    def action_copy(self):
        self.app.copy_to_clipboard("\n".join(self.text))
        self.notify("Copied the output.")

    def on_unmount(self):
        model.stop(self.proc)


# --- main screen --------------------------------------------------------------


class Table(DataTable):
    def _on_mouse_move(self, event):
        event.prevent_default()  # Textual would run DataTable's own handler again after this one.
        super()._on_mouse_move(event)
        if self.hover_row < 0:  # the header row: hovering it changes nothing
            self._set_hover_cursor(False)


def _pane(tab):
    """A pane whose bindings are its tab's action keys, live while its table has focus."""
    bindings = [Binding(a.key, f"app.act({i})") for i, a in enumerate(tab.actions)]
    if tab.selector:
        bindings.append(Binding(tab.selector.key, "app.choose"))
    return type(f"{tab.id.title()}Pane", (TabPane,), {"BINDINGS": bindings})


def selector_markup(tab, state):
    """The selector's line, each option a link that chooses it."""
    options, current = state
    parts = [
        f"[b]{escape(label)}[/]" if value == current else f"[@click=app.choose({json.dumps(value)})]{escape(label)}[/]"
        for value, label in options
    ]
    return f"[b ansi_cyan]{escape(model.display_key(tab.selector.key))}[/] {escape(tab.selector.label)}: " + "  ·  ".join(
        f"{'●' if value == current else '○'} {part}" for (value, _), part in zip(options, parts, strict=True)
    )


WIDE, TALL = 130, 40  # from here on the detail panel shows beside, or below, the table


class MainScreen(Screen):
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (WIDE, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-short"), (TALL, "-tall")]
    BINDINGS = [
        Binding("left,shift+tab", "app.tab(-1)", priority=True),
        Binding("right,tab", "app.tab(1)", priority=True),
        *(Binding(str(n), f"app.jump({n - 1})") for n in range(1, 10)),
        Binding("enter", "app.menu", priority=True),
        Binding("question_mark", "app.help"),
        Binding("slash", "app.filter"),
        Binding("escape", "app.clear_filter"),
        Binding("w", "app.where"),
        Binding("L", "app.logs"),
        Binding("o", "app.last_output"),
        Binding("exclamation_mark", "app.retry_root"),
        Binding("number_sign", "app.switch_root"),
        Binding("r", "app.reload"),
        Binding("q", "app.quit"),
    ]

    def __init__(self, tabs):
        super().__init__()
        self.tabs = tabs

    def compose(self) -> ComposeResult:
        yield Static(id="status")
        with TabbedContent(id="tabs"):
            for tab in self.tabs.values():
                with _pane(tab)(tab.title, id=tab.id):
                    if tab.selector:
                        yield Static(id=f"{tab.id}-selector", classes="selector")
                    yield Static(id=f"{tab.id}-summary", classes="summary")
                    with Container(classes="body"):
                        table = Table(id=f"{tab.id}-table", cursor_type="row")
                        for name, heading in tab.columns:
                            table.add_column(f"{heading}  ", key=name)  # room for the sort arrow
                        yield table
                        yield Static(id=f"{tab.id}-detail", classes="detail")
        yield Static(id="feedback")
        yield Static(id="keys")

    def on_mount(self):
        self.app.start()

    def on_resize(self, _):
        if self.app.rows:  # the first load has filled the tables
            self.app.selection_changed()
            self.app.show_status()

    def on_screen_resume(self):
        # Refreshes pause under dialogs; catch up once one closes.
        if self.app.rows:
            self.app.action_reload()


class ProxyTui(App):
    TITLE = "proxy-tui"
    CSS = """
    #status { height: auto; padding: 0 1; }
    Underline > .underline--bar { color: $accent; background: $border-blurred; }
    #tabs { height: 1fr; }
    #tabs ContentSwitcher { height: 1fr; }
    #tabs TabPane { height: 1fr; padding: 0; }
    .summary { display: none; height: auto; padding: 0 1; text-style: dim; }
    .selector { display: none; height: auto; padding: 0 1; }
    DataTable { background: $background; }
    #tabs DataTable { height: 1fr; }
    DataTable > .datatable--header { background: $background; color: $accent; text-style: bold; }
    .body { height: 1fr; }
    .detail { display: none; padding: 0 1; }
    .-tall #tabs DataTable { height: auto; max-height: 70%; }
    .-tall .detail { display: block; height: 1fr; border-top: solid $border-blurred; }
    .-wide .body { layout: horizontal; }
    .-wide #tabs DataTable { width: auto; max-width: 70%; height: 1fr; max-height: 100%; }
    .-wide .detail { display: block; width: 1fr; min-width: 40; border-top: none; border-left: solid $border-blurred; }
    #feedback { display: none; height: 1; padding: 0 1; }
    #keys { dock: bottom; height: auto; padding: 0 1; }
    ModalScreen { align: center middle; }
    .dialog { width: 76; max-width: 95%; height: auto; max-height: 90%; border: round $border; background: $background; padding: 0 1; }
    .dialog-title { text-style: bold; color: $accent; margin-bottom: 1; }
    .dialog-hint { width: 1fr; text-style: dim; margin-top: 1; }
    .dialog Input { width: 1fr; border: tall $border-blurred; }
    .dialog Input:focus { border: tall $border; }
    .form { width: 84; }
    .form TextArea { height: 9; max-height: 36vh; border: tall $border-blurred; }
    .form TextArea:focus { border: tall $border; }
    .form .fields { height: auto; max-height: 70vh; background: $background; }
    .match-form { height: 90vh; max-height: 30; }
    .match-form .fields { height: 1fr; max-height: 100%; }
    .match-form .preview { max-height: 2; overflow-y: auto; }
    .field { height: auto; }
    .field-label { width: 16; padding: 1 1 0 0; }
    .field-box { width: 1fr; height: auto; }
    /* A hint wraps under its box rather than run off the dialog's edge. */
    .field-hint { width: 1fr; text-style: dim; padding: 0 1; }
    .items { height: auto; }
    .items .item-list { height: auto; max-height: 8; border: none; padding: 0 1; background: $background; }
    .items .item-list > .option-list--option-highlighted { background: $background; text-style: none; }
    .items .item-list:focus > .option-list--option-highlighted { background: $block-hover-background; text-style: bold; }
    .form Select { width: 1fr; }
    .form Select > SelectCurrent { border: tall $border-blurred; background: $background; }
    .form Select:focus > SelectCurrent { border: tall $border; }
    .form Select > SelectOverlay { background: $background; }
    .form Collapsible { border: none; padding: 0; margin-top: 1; background: $background; }
    .form Collapsible > Contents { padding: 0; }
    .form CollapsibleTitle { padding: 0; color: $accent; }
    .form .preview { margin-top: 1; }
    .menu OptionList { height: auto; max-height: 20; border: none; padding: 0; background: $background; }
    /* An option list drops reverse video: the selected option gets the hover gray instead. */
    .menu OptionList > .option-list--option-highlighted { color: $foreground; background: $block-hover-background; text-style: bold; }
    .output { width: 95%; height: 90%; }
    .output RichLog { height: 1fr; background: $background; }
    """

    def __init__(self):
        super().__init__()
        self.states = _read_states()
        self.tabs = {t.id: t for t in TABS}
        self.latencies = {}
        tab = self.tabs["outbounds"]
        self.tabs[tab.id] = replace(tab, columns=[*tab.columns[:2], ("latency", "Latency"), *tab.columns[2:]])
        self.shown = model.available_tabs(self.states)
        self.rows = {}  # tab id -> {row key: row}
        self.filters = {}  # tab id -> text
        self.sorts = {}  # tab id -> (column, descending)
        self.collapsed = {}  # tree tab id -> keys of the groups folded away
        self.loaded = {}  # tab id -> the last load, refilled at once when sorting or filtering changes
        self.selectors = {}  # tab id -> its selector's (options, current) as last read
        self.status = []
        self.typed = {}  # action label -> {field: value} last run from its form
        self.feedback_timer = None
        self.last_output = None  # (title, text)
        self.retry = None  # (mode, argv, stdin) of the last run that only root could do
        self.animation_level = "none"  # tab switches land at once
        self.register_theme(THEME)
        self.theme = THEME.name

    def on_app_blur(self, event):
        # Textual drops focus when the terminal loses it, and the table's cursor and footer change with it.
        event.prevent_default()

    def get_default_screen(self):
        return MainScreen(self.tabs)

    def start(self):
        """Once the main screen is up: it owns every widget read here."""
        self.focus_table()
        self.show_tabs(self.shown)
        self.action_reload()
        self.set_interval(REFRESH_SECONDS, self.tick)

    def tick(self):
        if self.screen is self.main:
            self.action_reload()

    @property
    def main(self):
        return self.screen_stack[0]

    # --- navigation -----------------------------------------------------------

    def active_tab(self):
        return self.main.query_one("#tabs", TabbedContent).active

    def table(self, tab_id=None):
        return self.main.query_one(f"#{tab_id or self.active_tab()}-table", DataTable)

    def focus_table(self):
        self.table().focus()

    def action_tab(self, step):
        ids = self.shown
        current = ids.index(self.active_tab()) if self.active_tab() in ids else -1
        self.action_jump((current + step) % len(ids))

    def action_jump(self, index):
        if 0 <= index < len(self.shown):
            self.main.query_one("#tabs", TabbedContent).active = self.shown[index]

    def on_tabbed_content_tab_activated(self, _):
        self.focus_table()
        self.selection_changed()
        self.action_reload()

    def on_data_table_row_highlighted(self, _):
        self.selection_changed()

    def selection_changed(self):
        tab_id, row = self.active_tab(), self.selected_row()
        tab, actions = self.tabs[tab_id], self.applicable(row)
        _update(self.main.query_one(f"#{tab_id}-detail", Static), detail(tab, row, actions))
        width, height = self.size
        # The detail panel lists the row's actions when it shows; the key line need not repeat them.
        shown = [] if width >= WIDE or height >= TALL else [(f"act({tab.actions.index(a)})", model.display_key(a.key), model.short(a.label)) for a in actions]
        # The key keeps its color outside the link: a link's own color would cover it.
        items = [f"[b ansi_cyan]{escape(k)}[/] [@click=app.{action}]{escape(label)}[/]" for action, k, label in shown + KEY_LINE]
        _update(self.main.query_one("#keys", Static), pack(items, width - 2))

    # --- reading --------------------------------------------------------------

    def action_reload(self):
        tab_id = self.active_tab()
        if tab_id not in self.loaded:
            # Nothing has landed here yet, and an empty table reads as an empty tab.
            widget = self.main.query_one(f"#{tab_id}-summary", Static)
            _update(widget, Text("loading…"))
            widget.display = True
        self.load(tab_id)

    @work(thread=True, exclusive=True, group="load")
    def load(self, tab_id):
        try:
            model.new_load()
            states = _read_states()
            visible = model.available_tabs(states)
            status = _safe(status_text, states, fallback=["status unavailable"])
            rows, summary = model.load_tab(self.tabs[tab_id], states)
            self.selectors[tab_id] = model.selector_state(self.tabs[tab_id])
        except Exception as e:
            # A dead worker would leave the tab as it was, for good; the next refresh tries again.
            log_trace(f"load {tab_id}")
            states, visible, status = self.states, self.shown, self.status
            rows, summary = [], f"✗ load failed: {str(e) or type(e).__name__} (traceback in {trace_path()})"
        self.call_from_thread(self.fill, tab_id, states, visible, status, rows, summary)

    def show_status(self):
        _update(self.main.query_one("#status", Static), pack(self.status, self.size.width - 2))

    def refill(self, tab_id):
        if tab_id in self.loaded:
            self.fill(tab_id, *self.loaded[tab_id])

    def fill(self, tab_id, states, visible, status, rows, summary):
        try:
            self.fill_table(tab_id, states, visible, status, rows, summary)
        except Exception as e:
            log_trace(f"fill {tab_id}")
            widget = self.main.query_one(f"#{tab_id}-summary", Static)
            _update(widget, Text(f"✗ display failed: {str(e) or type(e).__name__} (traceback in {trace_path()})"))
            widget.display = True

    def fill_table(self, tab_id, states, visible, status, rows, summary):
        # Nothing read, after a read that worked: keep the last good view, so one bad refresh
        # does not blink every tab and row out and back.
        if not states and self.states:
            self.feedback("cannot read service states: showing the last good read", False)
            return
        rows = model.unique_keys(rows)
        if tab_id == "outbounds":
            for row in rows:
                row["latency"] = self.latencies.get(row["tag"], "")
        self.loaded[tab_id] = (states, visible, status, rows, summary)
        self.states, self.status = states, status
        # A read root could do: ! retries runs, not reads, so the way out is the whole TUI under sudo.
        if not self.tabs[tab_id].declared and model.needs_root(summary.splitlines(), 1):
            summary += "\n#: run proxy-tui as root with sudo"
        self.show_status()
        if visible != self.shown:
            self.show_tabs(visible)
            if tab_id not in visible:
                return  # show_tabs moved to another tab, which loads itself
        if text := self.filters.get(tab_id):
            rows = filter_rows(rows, self.tabs[tab_id].columns, text)
            note = " · clear to reorder" if tab_id == "routing" else ""
            summary = f"filter: {text} ({len(rows)} rows) · esc clears{note}" + (f"\n{summary}" if summary else "")
        elif self.tabs[tab_id].tree:
            rows = model.fold_rows(rows, self.collapsed.get(tab_id, set()))
        if sort := self.sorts.get(tab_id):
            rows = sorted(rows, key=lambda r: _natural(r.get(sort[0])), reverse=sort[1])
        widget = self.main.query_one(f"#{tab_id}-summary", Static)
        _update(widget, Text(printable(summary)))
        widget.display = bool(summary)
        if self.tabs[tab_id].selector:
            state = self.selectors.get(tab_id)
            widget = self.main.query_one(f"#{tab_id}-selector", Static)
            _update(widget, selector_markup(self.tabs[tab_id], state) if state else "")
            widget.display = bool(state)
        self.rows[tab_id] = {r["key"]: r for r in rows}
        tab, table = self.tabs[tab_id], self.table(tab_id)
        keys = [r["key"] for r in rows]
        if keys == [k.value for k in table.rows]:
            # The same rows: change only the cells that changed, so cursor and scroll stay put.
            for r in rows:
                for name, _ in tab.columns:
                    value = table_cell(name, r.get(name))
                    if table.get_cell(r["key"], name) != value:
                        table.update_cell(r["key"], name, value, update_width=name == "latency")
            self.selection_changed()
            return
        selected = self.selected_key(tab_id)
        position = table.cursor_row
        table.clear()
        for r in rows:
            table.add_row(*(table_cell(name, r.get(name)) for name, _ in tab.columns), key=r["key"])
        if selected in keys:
            table.move_cursor(row=keys.index(selected), animate=False)
        elif tab_id == "routing" and keys:
            table.move_cursor(row=min(position, len(keys) - 1), animate=False)
        self.selection_changed()

    def show_tabs(self, visible):
        tabs = self.main.query_one("#tabs", TabbedContent)
        for tab_id in self.tabs:
            (tabs.show_tab if tab_id in visible else tabs.hide_tab)(tab_id)
        for n, tab_id in enumerate(visible, 1):
            tabs.get_tab(tab_id).label = f"{n} {self.tabs[tab_id].title}"
        self.shown = visible
        if tabs.active not in visible and visible:
            tabs.active = visible[0]

    def selected_key(self, tab_id):
        table = self.table(tab_id)
        if not table.row_count:
            return None
        return table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value

    def selected_row(self):
        tab_id = self.active_tab()
        return (self.rows.get(tab_id) or {}).get(self.selected_key(tab_id))

    # --- acting ---------------------------------------------------------------

    def applicable(self, row):
        tab_id = self.active_tab()
        actions = model.applicable(self.tabs[tab_id], row)
        if tab_id == "routing" and self.filters.get(tab_id):
            return [a for a in actions if a.key not in ("plus", "minus")]
        return actions

    def check_action(self, action, parameters):
        if action in ("retry_root", "switch_root"):
            return model.can_elevate()
        # A row action that does not apply: its key does nothing.
        if action != "act" or self.screen is not self.main:
            return True
        return self.tabs[self.active_tab()].actions[parameters[0]] in self.applicable(self.selected_row())

    def action_menu(self):
        row = self.selected_row()
        title = row["key"] if row else self.tabs[self.active_tab()].title
        actions = self.applicable(row)
        if not actions:
            self.feedback(f"No actions for {title}.")
            return
        self.push_screen(Menu(title, actions), lambda a: a and self.perform(a, row))

    def on_data_table_row_selected(self, _):
        # Only a click on the highlighted row: enter is bound above the table.
        self.action_menu()

    def action_act(self, index):
        self.perform(self.tabs[self.active_tab()].actions[index], self.selected_row())

    def on_paste(self, event):
        """The terminal's paste, bracketed: whatever it carries is added to the tab it lands on, once confirmed.
        A prompt or a dialog takes its own paste, so this only fires on the table."""
        if self.screen is not self.main:
            return
        event.stop()
        argv, what, stdin = model.paste_argv(self.active_tab(), event.text)
        if argv is None:
            self.feedback(what, False)
        else:
            # Asked first: a web page can put a link in the clipboard, and one stray paste
            # would have root fetch its subscription.
            self.push_screen(Confirm(model.shown(argv, stdin=stdin)), lambda ok: ok and self.run_argv("run", argv, stdin))

    def action_where(self):
        self.perform(model.WHERE, None)

    def action_choose(self, value=None):
        """The tab's selector: value from a click on its line, else picked from a list."""
        tab = self.tabs[self.active_tab()]
        state = self.selectors.get(tab.id)
        if not tab.selector or not state:
            self.feedback("Nothing to choose here right now.")
            return

        def chosen(value):
            argv = value is not None and model.selector_argv(tab, value)
            if argv:
                self.run_argv("run", argv)

        if value is None:
            self.push_screen(Pick(tab.selector.label, *state), chosen)
        else:
            chosen(value)

    def on_data_table_header_selected(self, event):
        tab_id, name = self.active_tab(), event.column_key.value
        if self.tabs[tab_id].tree:
            self.feedback("This list keeps its order: the order it is picked or checked in.")
            return
        sort = self.sorts.pop(tab_id, None)
        if not sort or sort[0] != name:
            self.sorts[tab_id] = (name, False)
        elif not sort[1]:
            self.sorts[tab_id] = (name, True)
        table = self.table(tab_id)
        for column, heading in self.tabs[tab_id].columns:
            arrow = ("▼" if self.sorts[tab_id][1] else "▲") if self.sorts.get(tab_id, ("",))[0] == column else " "
            table.columns[column].label = Text(f"{heading} {arrow}")
        table._clear_caches()  # the header is cached with its old labels
        table.refresh()
        self.refill(tab_id)

    def action_filter(self):
        tab_id = self.active_tab()

        def apply(text):
            if text is None:
                return
            self.filters[tab_id] = text
            self.refill(tab_id)

        self.push_screen(Prompt("Filter rows", "words in any column, or column:value like list:learned; empty clears", self.filters.get(tab_id, "")), apply)

    def action_clear_filter(self):
        if self.filters.pop(self.active_tab(), ""):
            self.refill(self.active_tab())

    def action_logs(self):
        self.run_argv("suspend", ["logs"])

    def action_last_output(self):
        if self.last_output:
            self.push_screen(Output(*self.last_output, retry=self.retry is not None))
        else:
            self.feedback("Nothing has run yet.")

    def action_help(self):
        tab = self.tabs[self.active_tab()]
        text = Text()
        own = model.key_labels(a for a in tab.actions if model.offered(a))
        if tab.selector:
            own.append((tab.selector.key, f"choose the {tab.selector.label.lower()}"))
        for heading, keys in ((tab.title, own), ("Everywhere", GLOBAL_KEYS)):
            text.append(f"{heading}\n", style="bold")
            for key, label in keys:
                text.append(f"  {model.display_key(key):<9}", style=ACCENT)
                text.append(f"{label}\n")
            text.append("\n")
        text.append(f"Stuck? kill -USR1 {os.getpid()} writes where it is to {trace_path()}\n", style="dim")
        self.push_screen(Output("Keys", text))

    def perform(self, action, row):
        if action.mode == "fold":
            folded = self.collapsed.setdefault(self.active_tab(), set())
            folded.symmetric_difference_update({row["key"]})
            self.refill(self.active_tab())
            return

        def with_values(values=None):
            try:
                if action.fields:
                    argv, stdin = model.form_argv(action, row, values, self.states)
                else:
                    argv, stdin = action.argv(row, {}, self.states), action.stdin(row, {}) if action.stdin else None
            except (ValueError, IndexError) as e:  # an unbalanced quote in a typed command
                self.feedback(f"Cannot run that: {e}", False)
                return
            if model.needs_confirm(action, row):
                self.push_screen(Confirm(model.shown(argv)), lambda ok: ok and self.run_argv(action.mode, argv, stdin))
            else:
                self.run_argv(action.mode, argv, stdin)

        def filled(values):
            if values is not None:
                self.typed[action.label] = {k: v for k, v in values.items() if k not in {f.name for f in action.fields if f.secret}}
                with_values(values)

        if action.fields:
            title = action.label.removesuffix("…")
            remembered = self.typed.get(action.label)
            if self.active_tab() == "routing":
                if action.key == "n":
                    remembered = None
                elif row:
                    title += f" · {row['name']}"
            self.push_screen(Form(title[:1].upper() + title[1:], action, row, remembered), filled)
        else:
            with_values()

    def run_argv(self, mode, argv, stdin=None):
        """stdin: text proxy-ctl reads (argv says "-"); only for runs that stay in the TUI."""
        command = model.shown(argv)  # only shown: credentials blanked
        if mode in ("suspend", "pause"):
            self.foreground(mode, model.command_line(argv), model.is_command(argv))
            return
        # A wrapped QR code no longer scans: it scrolls sideways instead.
        dialog = Output(command, wrap="--qr" not in argv) if mode == "dialog" else None
        if dialog:
            self.push_screen(dialog)
        self.feedback(f"… {command}")
        self.stream(command, argv, dialog, mode == "copy", stdin)

    def foreground(self, mode, argv, declared=False):
        with self.suspend():
            ctl._run_foreground(argv, env=model.app_env() if declared or argv[1:2] in (["apps"], ["wrap"]) else None)
            if mode == "pause":
                try:
                    input("\n[enter] back to proxy-tui")
                except (EOFError, KeyboardInterrupt):
                    pass
        self.action_reload()

    @work(thread=True)
    def stream(self, command, argv, dialog, copy=False, stdin=None):
        out = []
        try:
            p = model.popen(argv, stdin=stdin)
            if dialog:
                dialog.proc = p
            for line in p.stdout:
                out.append(line.rstrip("\n"))
                if dialog:
                    self.call_from_thread(dialog.write, out[-1])
                elif out[-1].startswith("Progress: "):
                    self.call_from_thread(self.feedback, model.redact(out[-1]))
            status = p.wait()
        except OSError as e:
            out.append(f"cannot run proxy-ctl: {e}")
            status = 127
        self.call_from_thread(self.finish, command, argv, dialog, copy, out, status, stream_shown=True, stdin=stdin)

    def finish(self, command, argv, dialog, copy, out, status, stream_shown=False, stdin=None):
        """A run's end: the feedback line, the clipboard, and the dialog's tail."""
        if dialog and not stream_shown:
            for line in out:
                dialog.write(line)
        last = Text.from_ansi(next((line for line in reversed(out) if line.strip()), "")).plain.strip()
        # The bar is on screen for anyone to see: a link in it, copied or in an error, blanked.
        message = f"{model.redact(last)}  ({command})" if last else command
        self.last_output = (command, "\n".join(out))
        if argv[:2] == ["proxy", "outbounds"] and argv[2:3] in (["test"], ["rank"]):
            self.latencies.update(outbound_latencies(out))
        if status == -signal.SIGTERM and dialog:
            self.feedback(f"stopped: {command}", False)
            return
        if copy and not status and last:
            self.copy_to_clipboard(last)
            message = f"copied: {model.redact(last)}"
        if status:
            message = f"exit {status}: {message}"
            if dialog:
                dialog.write(f"\x1b[31m(exit status {status})\x1b[0m")
        hints = ["o: full output"] if len(out) > 1 and not dialog else []
        self.retry = None
        if model.needs_root(out, status, argv):
            self.retry = ("dialog" if dialog else "copy" if copy else "run", argv, stdin)
            hints.append("!: retry as root")
            if dialog:
                dialog.offer_retry()
        self.feedback(message, status == 0, hints)
        self.action_reload()

    def action_retry_root(self):
        if not self.retry:
            self.feedback("Nothing to retry as root.")
            return
        (mode, argv, *rest), self.retry = self.retry, None
        stdin = rest[0] if rest else None
        command = model.shown(argv, "sudo")
        root_argv = model.elevated(argv, "sudo")
        # sudo asks on the terminal, so the run happens there; the output comes back as usual.
        out = []
        with self.suspend():
            print(f"$ {command}", flush=True)
            try:
                # sudo asks for the password on the terminal itself, so stdin can carry the text.
                p = subprocess.Popen(
                    root_argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                    **({"stdin": subprocess.PIPE} if stdin is not None else {}),
                )
                model.feed(p, stdin)
            except OSError as e:
                p, status, out = None, 127, [f"cannot run sudo: {e}"]
            if p:
                # Ctrl-C at sudo's password prompt is sudo's to handle: raised here it would
                # escape the app and take the TUI down. Set after the fork, so sudo inherits
                # the handler it needs, as ctl._run_foreground does.
                old = signal.signal(signal.SIGINT, signal.SIG_IGN)
                try:
                    for line in p.stdout:
                        # Through a pipe proxy-ctl leaves its output as it is: shown, not obeyed.
                        print(printable(line), end="", flush=True)
                        out.append(line.rstrip("\n"))
                    status = p.wait()
                finally:
                    signal.signal(signal.SIGINT, old)
        dialog = Output(command, wrap="--qr" not in argv) if mode == "dialog" else None
        if dialog:
            self.push_screen(dialog)
        self.finish(command, argv, dialog, mode == "copy", out, status, stdin=stdin)

    def action_switch_root(self):
        def switch(ok):
            if not ok:
                return
            with self.suspend():
                # Asks here, once: the TUI under sudo then starts without asking again.
                status = ctl._run_foreground(["sudo", "-v"])
            if status:
                self.feedback("sudo: not authenticated", False)
            else:
                self.exit("root")

        self.push_screen(Confirm("sudo proxy-tui"), switch)

    def feedback(self, message, ok=None, hints=()):
        """The bar is one line: what to press next is pinned, so only the message is ellipsized."""
        icon, style = {True: ("✓ ", "green"), False: ("✗ ", "red"), None: ("", "")}[ok]
        text = Text(icon + printable(message), style=style, no_wrap=True, overflow="ellipsis")
        if tail := "".join(f"  · {h}" for h in hints):
            text.truncate(max(len(icon) + 1, self.size.width - 2 - len(tail)), overflow="ellipsis")
            text.append(tail, ACCENT)  # a rich style: the theme's ansi_* names are markup, not rich colors
        bar = self.main.query_one("#feedback", Static)
        bar.update(text)
        bar.display = True
        if self.feedback_timer:
            self.feedback_timer.stop()
        if ok is not None:
            self.feedback_timer = self.set_timer(FEEDBACK_SECONDS, lambda: setattr(bar, "display", False))


if __name__ == "__main__":
    if trace := open_trace():
        faulthandler.register(signal.SIGUSR1, file=trace, all_threads=True)
    if ProxyTui().run() == "root":
        # The wrapper by name: sudo resets the environment, and the wrapper sets it again.
        os.execvp("sudo", ["sudo", shutil.which("proxy-tui") or "proxy-tui"])
