---
name: pixel-art
description: Use when the person asks for pixel art with Aseprite — to draw or change a sprite, a character, an icon, a tile or tileset, an item, a portrait or a background, to animate one (idle, walk, run, attack, jump), or to export a sprite sheet, a GIF or frames for a game. Pixel art con Aseprite (dibuja o dibujar un sprite, un personaje, un ícono, un tile, un objeto, un fondo en píxeles; anima o animar un sprite, una animación de caminar, correr, atacar o saltar; exportar un spritesheet, una hoja de sprites o un GIF para un juego).
---

# Pixel art with `aseprite`

You place pixels by naming them, and you see the result as rows and as an image. Work so
that what you place is what you meant, and show the person early.

## 1. Decide before the first pixel

- **Size.** Small is harder to get wrong and reads as pixel art: 16x16 or 32x32 for an
  item, a tile or a small character, 64x64 for a detailed one. Rows of text stop being
  practical above about 48 pixels a side; past that, draw with ops, not rows.
- **Palette.** Take an existing one and stay inside it: `help` with the query
  `palettes` lists what this Aseprite has (PICO-8 and DB16 have 16 colours, DB32 and
  EDG32 have 32). `palettes NAME` shows each colour's symbol. Few colours, each with a
  job: a base, a shadow and a highlight for every material.
- **Layers.** One for each part that moves or changes by itself (body, eyes, weapon,
  shadow), named for what it is. A layer named first is under the ones named after.
- Say the size, the palette and the layers in one line, then draw.

## 2. Draw from the outside in

- Block the silhouette first, in one colour. If the shape does not read as a silhouette,
  detail will not save it.
- Then the base colours, then one shadow and one highlight a material, with the light
  from one side for the whole sprite. A shadow is darker and a little cooler, a highlight
  lighter and a little warmer, not the same hue made darker.
- An outline is one pixel wide. Under 32 pixels, one dark colour all round is safest
  (`{"op": "outline", "color": ...}` on the finished shape); on larger sprites, a darker
  shade of each area reads better than black.
- Keep lines clean: a diagonal steps by the same amount each time (1, 1, 1 or 2, 2, 2),
  and no pixel sits alone unless it is meant as a detail.
- Count every row. Each row of a cel has exactly the sprite's width in symbols. When a
  result says a row is short, count again; never pad.

## 3. Look at what came back

Every write returns the image and, after ops, the rows. Check them against what you
meant before the next step: the shape, the light, stray pixels, colours shown as `?`
(not in the palette). Fix what is wrong where it is, with `paste`, `pixels` or
`replace`; do not redraw the whole sprite for one mistake. Two or three passes are
enough: then show the person.

## 4. Animate by copying

- `{"op": "frame", "copy": N}` makes the next frame from frame N; then `move` or redraw
  only the part that changes. Never redraw every frame from nothing: the parts that
  should hold still will not.
- Start with the key poses, then the frames between them.
- An idle is 2 to 4 frames at 150 to 250 ms, the feet still and the body moving by one
  pixel; `pingpong` suits it. A walk is 6 to 8 frames (4 for a retro look) at 80 to
  120 ms. An attack is 4 to 6: a held frame before the strike, short frames for the
  strike itself.
- A loop's last frame must lead back into its first. The result says when two frames
  next to each other are the same picture.
- Name each animation with a tag, and set the durations.

## 5. Hand it over

- Open it for the person (action `open`), or export what they asked for: a GIF to look
  at (`scale` 4 to 8 so it is not tiny), a sheet with its JSON for a game
  (`"extrude": true` or `"padding": 1` against colours bleeding between frames).
- Say in a few lines what you made: size, palette, layers, animations and their
  timing. Then ask what to change.
- When they answer, read the sprite first (action `read`): they may have edited it in
  Aseprite. Change only what they asked for.
