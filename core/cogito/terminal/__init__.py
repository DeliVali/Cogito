"""Cogito in a terminal: the same core the desktop app uses, drawn as text.

It is a second client of `cogito serve` (`server/app.py`), so roles, permissions, commands,
sessions and services are the app's own and nothing is decided twice. It imports nothing of
the core but the shared leaves: everything goes through the loopback API.

- `link`: starts the core, talks to it and reads its events.
- `words`: every text the person sees, and the commands.
- `markdown`: a reply as styled lines, as it is written.
- `thread`: events to lines and state. Pure: no terminal and no network.
- `screen`: the message field, the lists and the live lines (prompt_toolkit).
- `session`: what a key, a message and a command do.
- `headless`: `cogito -p`, one message and out, for scripts.
"""
