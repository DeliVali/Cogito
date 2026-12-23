---
name: make-game
description: Use when the person asks for a game with Godot — to make, prototype, change, fix or export one, 2D or 3D, a platformer, a top-down game, a puzzle, a shooter, a runner, a menu or a level for it, a GDScript, a scene (.tscn), or a Godot project. En español, con Godot — haz, crea, hacer o programar un juego o videojuego en Godot, 2D o 3D, de plataformas, un nivel, un menú, un enemigo, el movimiento del jugador, un script de GDScript, una escena, arreglar un juego que no funciona, exportar el juego para Windows, Linux, Mac o web.
---

# Making games with `godot`

You write the files with `write` and `edit`; `godot` tells you whether they work. A game
that loads is not a game that works: nothing is done until `run` played it and the scene
at the end says what you meant.

## 1. Start with something that moves

Say in two lines what the first version is: what the player does, how one wins or loses.
For a vague request ("a platformer"), choose, say it, and go. Then, in this order:

1. `new` with `path`, `name`, the window size in `settings` and the input actions in
   `controls`. Name the actions for what they do (`jump`, `move_left`), with a key and a
   gamepad button each.
2. `main.tscn` and one script for the player. Coloured shapes stand for the art.
3. `check`, then `run` with `inputs` that play it.

Only when that works, add the next thing. One thing a round: enemies, then score, then
sound, then a menu.

## 2. Scenes by hand

A `.tscn` is text. The order is fixed: the header, every `ext_resource`, every
`sub_resource`, then the nodes, parents before children. `parent="."` is the root's child,
and deeper ones give the path without the root's name.

```
[gd_scene format=3]

[ext_resource type="Script" path="res://player.gd" id="1"]
[ext_resource type="PackedScene" path="res://coin.tscn" id="2"]

[sub_resource type="RectangleShape2D" id="box"]
size = Vector2(32, 32)

[node name="Main" type="Node2D"]

[node name="Player" type="CharacterBody2D" parent="."]
position = Vector2(100, 200)
script = ExtResource("1")

[node name="Shape" type="CollisionShape2D" parent="Player"]
shape = SubResource("box")

[node name="Coin" parent="." instance=ExtResource("2")]
```

- A body or an area needs a `CollisionShape2D` child with a shape, or nothing touches it.
- Something that appears many times (an enemy, a coin, a bullet) is its own scene.
- Connect signals in `_ready` (`body_entered.connect(_on_body_entered)`): it shows in the
  script, where a scene's `[connection]` line is easy to forget.
- Levels, menus and lists of many equal things are shorter built in a script than written
  as a hundred nodes.

## 3. Godot 4, not 3

What you remember may be Godot 3. When a name is not certain, call `docs` first.

- `CharacterBody2D`: set `velocity`, then `move_and_slide()` with no arguments, in
  `_physics_process`. Gravity is yours to add: `velocity += get_gravity() * delta`.
- `await get_tree().create_timer(1.0).timeout`, not `yield`. `create_tween()`, not a node.
- `@export var speed := 200.0`, `@onready var label: Label = $UI/Label`.
- `scene.instantiate()`, `get_tree().change_scene_to_file("res://menu.tscn")`.
- While physics is running, `call_deferred("add_child", node)` or `queue_free()`.
- Something every scene needs (score, settings) is an autoload:
  `configure` with `{"autoload/Game": "*res://game.gd"}`, then `Game.score` anywhere.

## 4. Play it like the person will

`run` takes a fraction of a second, so use it after every change:

- Play what you just made: walk into the coin, fall in the hole, press the button.
- Read the end: did the player move, did the score change, is the coin gone, did the text
  say so? Values that matter (score, lives, state) are script variables, so they show.
- Then play the ways it breaks: doing nothing for ten seconds, holding two keys, losing.
- An error says `res://file.gd:line`. Fix the first one: the rest often follow from it.

Call `look` once the thing works, to see what `run` cannot say: overlaps, colours, text
that does not fit. It opens a window on the person's screen for a moment.

## 5. Hand it over

Tell the person the keys and what is missing, and offer `play`. `export` needs export
templates that the person installs once from Godot; when they are missing the tool says
how. Never say a game works on a system it was only exported for.
