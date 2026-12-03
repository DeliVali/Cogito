"""`flstudio`, `fl_plugins` and `fl_live`: FL Studio projects, plugins and the open program.

This package uses the music core of `cogito.tools.lmms`: the note text (`score`), the
review of a piece (`review`) and the view it reviews (`mmp.ProjectView`, `TrackView`,
`DRUM_KIT`). That is a decision, not an accident: both tools write the same notes and get
the same review. It may import those three modules and nothing else of `lmms`, and `lmms`
never imports this package. The core moves to a package of its own when a third program
needs it.
"""
