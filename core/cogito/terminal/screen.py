"""What the person types in and what moves while the model works, below a conversation that is
already the terminal's own text.

prompt_toolkit draws only these last lines and redraws them when something changed; every
finished line is printed above and forgotten. No alternate screen, so scrolling, searching and
copying are the terminal's, over ssh and inside tmux too.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from prompt_toolkit.application import Application, in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, has_completions
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import History
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import (
    BufferControl,
    ConditionalContainer,
    Dimension,
    FormattedTextControl,
    HSplit,
    Layout,
    Window,
)
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.layout.processors import BeforeInput, ConditionalProcessor, PasswordProcessor
from prompt_toolkit.output import ColorDepth, create_output
from prompt_toolkit.shortcuts import print_formatted_text
from prompt_toolkit.styles import Style

from . import words
from .markdown import Line, wrap

#: The terminal's own sixteen colors, so its theme, light or dark, decides how they look.
STYLE = Style.from_dict(
    {
        "strong": "bold",
        "emphasis": "italic",
        "heading": "bold",
        "code": "ansicyan",
        "block": "",
        "link": "underline",
        "quiet": "ansibrightblack",
        "mine": "bold",
        "good": "ansigreen",
        "bad": "ansired",
        "warn": "ansiyellow",
        "role": "bold ansiblue",
        "added": "ansigreen",
        "removed": "ansired",
        "chosen": "bold ansicyan",
        "mode": "ansiyellow",
        "completion-menu": "bg:default",
        "completion-menu.completion": "bg:default fg:default",
        "completion-menu.completion.current": "bg:default bold fg:ansicyan noreverse",
        "completion-menu.meta.completion": "bg:default fg:ansibrightblack",
        "completion-menu.meta.completion.current": "bg:default fg:ansibrightblack",
        "scrollbar.background": "bg:default",
        "scrollbar.button": "bg:ansibrightblack",
    }
)
#: A key pressed for the message must not answer a question that just appeared.
GRACE = 0.6
MENU_ROWS = 10


def formatted(line: Line) -> FormattedText:
    return FormattedText([(f"class:{style}" if style else "", text) for style, text in line])


@dataclass(slots=True)
class Row:
    value: Any
    label: str
    note: str = ""
    #: Drawn before the label: ``✓`` for the one in use, say.
    mark: str = ""


@dataclass(slots=True)
class Menu:
    """A list to choose from, or with `ask` a field to fill in."""

    title: str
    rows: list[Row] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    #: Typing filters the rows.
    search: bool = False
    #: The field's label; "" for a list.
    ask: str = ""
    secret: bool = False
    #: What the field holds from the start.
    value: str = ""
    #: Other keys: key to (text for the hint, what it does with the chosen row). What it
    #: answers replaces the rows; True closes the menu.
    keys: dict[str, tuple[str, Callable[[Row | None], Awaitable[Any]]]] = field(
        default_factory=dict
    )
    #: Asked while the model works: the first moments' keys are not answers.
    guarded: bool = False
    at: int = 0
    shown_at: float = 0.0
    done: asyncio.Future | None = None
    note: str = ""


class Screen:
    def __init__(
        self,
        *,
        completer: Completer,
        history: History,
        submit: Callable[[str], Awaitable[None]],
        interrupt: Callable[[], Awaitable[None]],
        cycle_mode: Callable[[], Awaitable[None]],
        details: Callable[[], Awaitable[None]],
        rewind: Callable[[], Awaitable[None]],
        live: Callable[[int], list[Line]],
        status: Callable[[], Line],
        working: Callable[[], bool],
        typed: Callable[[], None],
    ) -> None:
        self._submit, self._interrupt, self._live = submit, interrupt, live
        self._status, self._working = status, working
        self._menus: list[Menu] = []
        self._out: list[Line] = []
        self._flushing = False
        self._note = ""
        self._note_until = 0.0
        self._leaving = 0.0
        self._typed_at = 0.0
        self._tasks: set[asyncio.Task] = set()
        output = create_output()
        # Asking the terminal where the cursor is costs a round trip that a slow ssh shows.
        if hasattr(output, "enable_cpr"):
            output.enable_cpr = False
        self.output = output
        depth = ColorDepth.DEPTH_1_BIT if os.environ.get("NO_COLOR") else ColorDepth.DEPTH_4_BIT
        self._depth = depth

        self.composer = Buffer(
            multiline=True,
            completer=completer,
            complete_while_typing=True,
            history=history,
            tempfile_suffix=".md",
            on_text_changed=lambda _b: self._on_typed(typed),
        )
        self.field = Buffer(multiline=False, on_text_changed=lambda _b: self._on_filter())
        keys = self._bindings(cycle_mode, details, rewind)
        in_menu = Condition(lambda: bool(self._menus))
        secret = Condition(lambda: bool(self._menus) and self._menus[-1].secret)

        def prefix(line_number: int, wrap_count: int) -> FormattedText:
            first = line_number == 0 and wrap_count == 0
            return FormattedText([("class:chosen", "› " if first else "  ")])

        self._compose_window = Window(
            BufferControl(self.composer, focusable=True),
            wrap_lines=True,
            get_line_prefix=prefix,
            height=Dimension(min=1, max=10),
            dont_extend_height=True,
        )
        self._field_window = Window(
            BufferControl(
                self.field,
                input_processors=[
                    ConditionalProcessor(PasswordProcessor(char="•"), secret),
                    BeforeInput(self._field_label),
                ],
            ),
            height=1,
            dont_extend_height=True,
        )
        needs_field = Condition(
            lambda: bool(self._menus) and (self._menus[-1].search or bool(self._menus[-1].ask))
        )
        quiet_rule = Window(char="─", height=1, style="class:quiet")
        body = HSplit(
            [
                Window(
                    FormattedTextControl(self._live_text), dont_extend_height=True, wrap_lines=False
                ),
                ConditionalContainer(
                    HSplit(
                        [
                            Window(
                                FormattedTextControl(self._menu_head),
                                dont_extend_height=True,
                                wrap_lines=True,
                            ),
                            ConditionalContainer(self._field_window, needs_field),
                            Window(
                                FormattedTextControl(
                                    self._menu_rows, focusable=True, show_cursor=False
                                ),
                                dont_extend_height=True,
                            ),
                        ]
                    ),
                    in_menu,
                ),
                ConditionalContainer(
                    HSplit(
                        [
                            quiet_rule,
                            self._compose_window,
                            ConditionalContainer(
                                CompletionsMenu(max_height=8, scroll_offset=1), has_completions
                            ),
                        ]
                    ),
                    ~in_menu,
                ),
                Window(FormattedTextControl(self._status_text), height=1),
            ]
        )
        self._rows_window = body.children[1].content.children[2]
        self.app: Application[int] = Application(
            layout=Layout(body, focused_element=self._compose_window),
            key_bindings=keys,
            style=STYLE,
            output=output,
            color_depth=depth,
            full_screen=False,
            mouse_support=False,
            erase_when_done=True,
            min_redraw_interval=0.03,
        )
        self.app.ttimeoutlen = 0.05
        self.app.timeoutlen = 0.2

    # -- drawing ------------------------------------------------------------------------------

    @property
    def width(self) -> int:
        return max(20, self.output.get_size().columns)

    def _live_text(self) -> FormattedText:
        pieces: list[tuple[str, str]] = []
        for line in self._live(self.width - 1):
            pieces.extend(formatted(line))
            pieces.append(("", "\n"))
        return FormattedText(pieces[:-1])

    def _status_text(self) -> FormattedText:
        if self._note and time.monotonic() < self._note_until:
            return FormattedText([("class:warn", self._note)])
        room, pieces = self.width - 1, []
        for style, text in self._status():
            if room <= 0:
                break
            pieces.append((f"class:{style}" if style else "", text[:room]))
            room -= len(text)
        return FormattedText(pieces)

    def _field_label(self) -> FormattedText:
        menu = self._menus[-1] if self._menus else None
        return FormattedText([("class:quiet", f"{(menu.ask if menu else '') or 'Buscar'}: ")])

    def _menu_head(self) -> FormattedText:
        menu = self._menus[-1]
        pieces: list[tuple[str, str]] = [("class:strong", menu.title)]
        for text in menu.lines:
            for line in wrap([("", text)], self.width - 1, [("quiet", "  ")]):
                pieces.append(("", "\n"))
                pieces.extend(formatted(line))
        return FormattedText(pieces)

    def _found(self, menu: Menu) -> list[Row]:
        wanted = words.plain(self.field.text).split() if menu.search else []
        return [
            row
            for row in menu.rows
            if all(word in words.plain(f"{row.label} {row.note}") for word in wanted)
        ]

    def _menu_rows(self) -> FormattedText:
        menu = self._menus[-1]
        rows = self._found(menu)
        menu.at = max(0, min(menu.at, len(rows) - 1))
        room = max(3, min(MENU_ROWS, self.output.get_size().rows - 6 - len(menu.lines)))
        first = max(0, min(menu.at - room // 2, len(rows) - room))
        pieces: list[tuple[str, str]] = []
        for index, row in enumerate(rows[first : first + room], first):
            here = index == menu.at
            number = f"{index + 1}. " if not menu.search and len(rows) < 10 else ""
            label = (
                f"{'›' if here else ' '} {number}{f'{row.mark} ' if row.mark else ''}{row.label}"
            )
            pieces.append(("class:chosen" if here else "", label[: self.width - 1]))
            if row.note and len(label) + 5 < self.width:
                pieces.append(("class:quiet", f"  {row.note}"[: self.width - 1 - len(label)]))
            pieces.append(("", "\n"))
        if len(rows) > room:
            pieces.append(("class:quiet", f"  {menu.at + 1} de {len(rows)}\n"))
        elif not rows and not menu.ask:
            pieces.append(("class:quiet", "  Sin resultados\n"))
        if menu.note:
            pieces.append(("class:warn", f"  {menu.note}\n"))
        hints = [] if menu.ask else ["↑ ↓ elegir"]
        hints += [
            "Enter aceptar",
            *(f"{_KEY_NAMES.get(key, key)} {text}" for key, (text, _) in menu.keys.items() if text),
            "Esc cerrar",
        ]
        pieces.append(("class:quiet", f"  {' · '.join(hints)}"[: self.width - 1]))
        return FormattedText(pieces)

    def print(self, lines: Iterable[Line]) -> None:
        """Lines for the terminal's own history. They join what waits and go out together."""
        self._out.extend(lines)
        if self._out and not self._flushing:
            self._flushing = True
            self.spawn(self._flush())

    async def _flush(self) -> None:
        # What the same burst of events adds goes in one write.
        await asyncio.sleep(0.02)
        self._flushing = False
        self.flush()

    def flush(self) -> None:
        lines, self._out = self._out, []
        if not lines:
            return
        running = self.app.is_running
        if running:
            self.app.renderer.erase()
        print_lines(lines, self.output, self._depth)
        if running:
            self.app._redraw()

    def note(self, text: str, seconds: float = 4.0) -> None:
        """A passing word in the status line."""
        self._note, self._note_until = text, time.monotonic() + seconds
        self.redraw()
        if text:
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_later(seconds + 0.05, self.redraw)

    def redraw(self) -> None:
        self.app.invalidate()

    def bell(self) -> None:
        self.output.bell()
        self.output.flush()

    def title(self, text: str) -> None:
        if text:
            self.output.set_title(text)
        else:
            self.output.clear_title()
        self.output.flush()

    def spawn(self, work: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- lists --------------------------------------------------------------------------------

    async def choose(self, menu: Menu) -> Any:
        """The chosen row's value, the text of a field, or None when it was closed."""
        menu.done = asyncio.get_running_loop().create_future()
        self._menus.append(menu)
        self._show()
        try:
            return await menu.done
        finally:
            if menu in self._menus:
                self._menus.remove(menu)
            self._show()

    def close(self, menu: Menu) -> None:
        if menu.done is not None and not menu.done.done():
            menu.done.set_result(None)

    @property
    def menu(self) -> Menu | None:
        return self._menus[-1] if self._menus else None

    def _show(self) -> None:
        held = self._menus[-1].value if self._menus else ""
        self.field.reset(Document(held))
        if self._menus:
            menu = self._menus[-1]
            menu.shown_at = time.monotonic()
            window = self._field_window if menu.search or menu.ask else self._rows_window
        else:
            window = self._compose_window
        with contextlib.suppress(ValueError):
            self.app.layout.focus(window)
        self.redraw()

    def _on_filter(self) -> None:
        if self._menus:
            self._menus[-1].at = 0

    def _on_typed(self, typed: Callable[[], None]) -> None:
        self._typed_at = time.monotonic()
        if len(self.composer.text) == 1:
            typed()

    def _too_soon(self, menu: Menu) -> bool:
        return menu.guarded and time.monotonic() - menu.shown_at < GRACE

    def _accept(self, menu: Menu) -> None:
        if self._too_soon(menu) or menu.done is None or menu.done.done():
            return
        if menu.ask:
            menu.done.set_result(self.field.text)
        elif rows := self._found(menu):
            menu.done.set_result(rows[min(menu.at, len(rows) - 1)].value)

    # -- keys ---------------------------------------------------------------------------------

    def _bindings(self, cycle_mode: Any, details: Any, rewind: Any) -> KeyBindings:
        keys = KeyBindings()
        in_menu = Condition(lambda: bool(self._menus))
        listing = Condition(lambda: bool(self._menus) and not self._menus[-1].ask)
        plain_list = Condition(
            lambda: bool(self._menus) and not self._menus[-1].ask and not self._menus[-1].search
        )
        writing = ~in_menu

        @keys.add("up", filter=listing)
        @keys.add("c-p", filter=listing)
        def _(event: KeyPressEvent) -> None:
            self._menus[-1].at -= 1

        @keys.add("down", filter=listing)
        @keys.add("c-n", filter=listing)
        def _(event: KeyPressEvent) -> None:
            self._menus[-1].at += 1

        @keys.add("pagedown", filter=listing)
        def _(event: KeyPressEvent) -> None:
            self._menus[-1].at += MENU_ROWS

        @keys.add("pageup", filter=listing)
        def _(event: KeyPressEvent) -> None:
            self._menus[-1].at = max(0, self._menus[-1].at - MENU_ROWS)

        @keys.add("enter", filter=in_menu, eager=True)
        def _(event: KeyPressEvent) -> None:
            self._accept(self._menus[-1])

        for digit in "123456789":

            @keys.add(digit, filter=plain_list)
            def _(event: KeyPressEvent, at: int = int(digit) - 1) -> None:
                menu = self._menus[-1]
                if at < len(menu.rows):
                    menu.at = at
                    self._accept(menu)

        @keys.add("escape", filter=in_menu)
        @keys.add("c-c", filter=in_menu, eager=True)
        def _(event: KeyPressEvent) -> None:
            menu = self._menus[-1]
            if not self._too_soon(menu):
                self.close(menu)

        def has(key: str) -> Condition:
            return Condition(lambda: bool(self._menus) and key in self._menus[-1].keys)

        for key in _KEY_NAMES:

            @keys.add(key, filter=has(key), eager=True)
            def _(event: KeyPressEvent, key: str = key) -> None:
                self.spawn(self._press(self._menus[-1], key))

        # the message

        @keys.add("enter", filter=writing)
        def _(event: KeyPressEvent) -> None:
            buffer = self.composer
            state = buffer.complete_state
            if state and state.current_completion:
                buffer.apply_completion(state.current_completion)
                return
            if buffer.document.char_before_cursor == "\\":
                buffer.delete_before_cursor()
                buffer.insert_text("\n")
                return
            # A command named only in part, as the list shows it, is that command. One that
            # cannot run without more waits for it.
            if (
                state
                and state.completions
                and buffer.text.startswith("/")
                and " " not in buffer.text
            ):
                buffer.apply_completion(state.completions[0])
                command = words.BY_NAME.get(buffer.text.strip()[1:])
                if command is not None and command.needs:
                    return
            text = buffer.text
            buffer.reset(append_to_history=bool(text.strip()))
            self.spawn(self._submit(text))

        @keys.add("escape", "enter", filter=writing)
        @keys.add("c-j", filter=writing)
        def _(event: KeyPressEvent) -> None:
            self.composer.insert_text("\n")

        @keys.add("tab", filter=writing)
        def _(event: KeyPressEvent) -> None:
            buffer = self.composer
            if buffer.complete_state:
                state = buffer.complete_state
                chosen = state.current_completion or (
                    state.completions[0] if state.completions else None
                )
                if chosen:
                    buffer.apply_completion(chosen)
            else:
                buffer.start_completion(select_first=False)

        @keys.add("escape", filter=writing & has_completions)
        def _(event: KeyPressEvent) -> None:
            self.composer.cancel_completion()

        @keys.add("escape", filter=writing & ~has_completions)
        def _(event: KeyPressEvent) -> None:
            if self._working():
                self.spawn(self._interrupt())

        @keys.add("escape", "escape", filter=writing & ~has_completions)
        def _(event: KeyPressEvent) -> None:
            if self._working():
                self.spawn(self._interrupt())
            elif not self.composer.text:
                self.spawn(rewind())

        @keys.add("s-tab", filter=writing)
        def _(event: KeyPressEvent) -> None:
            self.spawn(cycle_mode())

        @keys.add("c-o")
        def _(event: KeyPressEvent) -> None:
            self.spawn(details())

        @keys.add("c-g", filter=writing)
        @keys.add("c-x", "c-e", filter=writing)
        def _(event: KeyPressEvent) -> None:
            if os.name == "nt" and not (os.environ.get("VISUAL") or os.environ.get("EDITOR")):
                os.environ["EDITOR"] = "notepad"
            self.composer.open_in_editor()

        @keys.add("c-l")
        def _(event: KeyPressEvent) -> None:
            self.app.renderer.clear()

        @keys.add("c-c", filter=writing, eager=True)
        def _(event: KeyPressEvent) -> None:
            if self.composer.text:
                self.composer.reset(append_to_history=True)
            elif self._working():
                self.spawn(self._interrupt())
            elif time.monotonic() - self._leaving < 2:
                self.app.exit(result=0)
            else:
                self._leaving = time.monotonic()
                self.note("Ctrl+C otra vez para salir", 2)

        @keys.add("c-d", filter=writing & Condition(lambda: not self.composer.text))
        def _(event: KeyPressEvent) -> None:
            self.app.exit(result=0)

        if os.name == "posix":

            @keys.add("c-z", filter=writing)
            def _(event: KeyPressEvent) -> None:
                self.app.suspend_to_background()

        return keys

    async def _press(self, menu: Menu, key: str) -> None:
        if self._too_soon(menu):
            return
        rows = self._found(menu)
        chosen = rows[min(menu.at, len(rows) - 1)] if rows else None
        answer = await menu.keys[key][1](chosen)
        if answer is True:
            self.close(menu)
        elif isinstance(answer, list):
            menu.rows = answer
        self.redraw()

    # -- the whole of something ------------------------------------------------------------------

    async def page(self, title: str, lines: Sequence[Line]) -> None:
        """Read something long on its own screen, and come back to the conversation."""
        top = 0
        keys = KeyBindings()

        def height() -> int:
            return max(1, self.output.get_size().rows - 1)

        def text() -> FormattedText:
            pieces: list[tuple[str, str]] = []
            for line in lines[top : top + height()]:
                pieces.extend(formatted([(style, part) for style, part in line]))
                pieces.append(("", "\n"))
            return FormattedText(pieces)

        def move(by: int) -> Callable[[KeyPressEvent], None]:
            def go(event: KeyPressEvent) -> None:
                nonlocal top
                top = max(
                    0,
                    min(
                        top + (by if abs(by) > 1 or by in (1, -1) else 0),
                        max(0, len(lines) - height()),
                    ),
                )

            return go

        for names, by in (
            (("up", "k"), -1),
            (("down", "j", "enter"), 1),
            (("home", "g"), -(10**9)),
            (("end", "G"), 10**9),
        ):
            for name in names:
                keys.add(name)(move(by))

        @keys.add("pagedown")
        @keys.add("space")
        def _(event: KeyPressEvent) -> None:
            move(max(2, height() - 1))(event)

        @keys.add("pageup")
        def _(event: KeyPressEvent) -> None:
            move(-max(2, height() - 1))(event)

        @keys.add("q")
        @keys.add("escape")
        @keys.add("c-c")
        @keys.add("c-o")
        def _(event: KeyPressEvent) -> None:
            event.app.exit()

        def bar() -> FormattedText:
            end = min(len(lines), top + height())
            return FormattedText(
                [("class:quiet", f"{title} · {end} de {len(lines)} · q cerrar"[: self.width - 1])]
            )

        pager: Application[None] = Application(
            layout=Layout(
                HSplit(
                    [
                        Window(FormattedTextControl(text, focusable=True, show_cursor=False)),
                        Window(FormattedTextControl(bar), height=1),
                    ]
                )
            ),
            key_bindings=keys,
            style=STYLE,
            full_screen=True,
            color_depth=self._depth,
            output=self.output,
        )
        pager.ttimeoutlen = 0.05
        async with in_terminal():
            await pager.run_async()

    async def aside(self, work: Callable[[], None]) -> None:
        """Hand the terminal to something else, an editor say, and take it back."""
        async with in_terminal():
            await asyncio.to_thread(work)


#: The keys a list may use besides moving and accepting.
_KEY_NAMES = {
    "delete": "Supr",
    "c-z": "Ctrl+Z",
    "left": "←",
    "right": "→",
    "c-r": "Ctrl+R",
    "c-a": "Ctrl+A",
    "c-t": "Ctrl+T",
}


def print_lines(lines: Iterable[Line], output: Any = None, depth: ColorDepth | None = None) -> None:
    pieces: list[tuple[str, str]] = []
    for line in lines:
        pieces.extend(formatted(line))
        pieces.append(("", "\n"))
    if output is None:
        sys.stdout.write("".join(text for _, text in pieces))
        return
    print_formatted_text(
        FormattedText(pieces),
        end="",
        style=STYLE,
        output=output,
        color_depth=depth,
        include_default_pygments_style=False,
    )
