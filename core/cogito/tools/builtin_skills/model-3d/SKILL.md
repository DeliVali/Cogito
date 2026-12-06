---
name: model-3d
description: Use when the person asks for a 3D model with Blender — an object, furniture, a building, a prop, a low poly game asset, a 3D scene, a mesh, a part for 3D printing, a render of it, a GLB, glTF, FBX, OBJ or STL of it, or a .blend. En español, con Blender — modela o modelar en 3D un objeto, un mueble, un edificio, una escena 3D, una malla, un asset low poly, una pieza para imprimir en 3D o impresión 3D, un render, un GLB, FBX, OBJ o STL, un .blend, un modelo 3D.
---

# Building 3D models with `blender`

You do not see what you build. Every run returns each part's size and position and names
the parts that touch nothing; `look` returns a picture. Work so that those two tell you
when something is wrong, and ask the person early.

## 1. Plan the parts before any code

Say in a few lines what the object is made of: each part's name, its size in metres and
where it goes. Use real sizes: a chair's seat is about 0.45 m up, a table 0.75, a door
2.0 by 0.9. z is up and the ground is z = 0: stand the object on it, centred on x = 0,
y = 0. For a vague request ("a lamp"), choose a kind, say which in one line, and go.

## 2. Block it out

One `run` with a box, cylinder or sphere per part (`kit.box`, `kit.cylinder`, ...), each
at its real size. Name every part: the name is how you change it later, and creating a
name again replaces that part. Place parts against each other instead of working out
coordinates: `kit.place(leg, on="ground")`, `kit.place(top, on=leg)`,
`kit.align(shelf, to=frame, x="center")`. Then read what the run returns:

- a part that "touches nothing" is in the wrong place: move it by the amount given;
- compare each size with your plan.

Fix and run again until nothing floats. Then call `look` once.

## 3. Give it its shape

Change one thing per run, and read the result each time.

- Rounded edges: `kit.bevel(obj, width=0.005)`. Soft shapes: `kit.subdivide(obj)`.
- Holes and cut-outs: `kit.boolean(body, cutter, "difference")`.
- Turned shapes (vases, bottles, wheels, table legs): `kit.lathe(name, [(radius, z), ...])`;
  its `at` is where the profile's z = 0 goes, not its centre.
- A flat outline with thickness (brackets, plates, floor plans): `kit.extrude`.
- Handles, pipes, cables: `kit.tube(name, [(x, y, z), ...], radius)`.
- The other side: `kit.mirror(part, "x")`. A row of copies: `kit.array(part, count, offset)`.
- Parts that move as one: `kit.group(name, parts)`; `place`, `align`, `resize`,
  `duplicate` and `mirror` on the group act on all its parts.

`docs` lists every helper. For anything else use `bpy`, and ask `docs` for the name
first: names differ between Blender versions. When a script fails, its error says which
names exist; fix that line and run again.

## 4. Materials and light

`kit.material("Oak", color="#9C6B3F", roughness=0.6, to=[...])`. Metal is `metallic=1`,
glass `transmission=1`, a lamp `emission="#FFD9A0"`. For a final image add
`kit.camera(...)`, one or two `kit.light(...)` and `kit.world(...)`, then `render`.

## 5. Look, then hand it over

Call `look` after the block-out and before you finish, not after every run. Check the
picture against the plan: proportions, a part in the wrong place, something missing.
Then `open` it for the person, or `export` what they asked for: `.glb` for games and the
web, `.stl` for 3D printing (the export says when the mesh is not watertight). Say in a
few lines what you built and how large it is, and ask what to change.

## 6. Working in the person's Blender

Once `open` has started Blender, your runs happen in that window: the person watches each
change and can undo it with Ctrl+Z. They work there too, so `read` before you change
something: it says what they selected and what they changed. When they say "this one" or
"what I selected", that is the active object `read` names. `look` with `views`
`["window"]` shows their viewport as they see it. Keep each run small there: a script
that fails is undone, and one that runs long holds their window until it ends.

## What this is good at

Furniture, buildings, mechanical parts, props and low-poly assets: things made of clear
parts. Characters, animals, faces and other organic shapes come out crude this way. Say
so before starting one, and offer a simple stylised version.
