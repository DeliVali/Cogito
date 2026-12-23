extends SceneTree
## Runs inside the person's Godot, as `--script` (`tools/godot/tool.py`): does one job
## and writes what came of it. The job is a JSON file, its path the only user argument.
##
##   check  load every script, scene and resource of the project
##   play   run a scene for some seconds, sending input and taking pictures on the way
##   set    write settings and input actions into `project.godot`, as the editor would
##
## A project's autoloads are in the tree and its global names registered before
## `_initialize` runs (main.cpp, 4.7.1), which `--check-only` does not do: there a script
## that names an autoload is a false error.

const MAX_NODES := 120
const MAX_VARS := 12
const TEXT := 120

var job: Dictionary = {}
var result: Dictionary = {}
var clock := 0.0
var frames := 0
var events: Array = []
var pictures: Array = []
var drawing := false
var ended := false
var first_tree: Array = []


func _initialize() -> void:
	var arguments := OS.get_cmdline_user_args()
	if arguments.is_empty():
		quit(2)
		return
	job = JSON.parse_string(FileAccess.get_file_as_string(arguments[0]))
	match job.get("action"):
		"check": _check()
		"set": _configure()
		"play": _play()


# -- check ------------------------------------------------------------------------------


func _check() -> void:
	var bad: Array = []
	for path: String in job.get("files", []):
		# Named before it is loaded: the errors Godot prints next are this file's.
		print("COGITO-FILE ", path)
		var loaded := ResourceLoader.load(path, "", ResourceLoader.CACHE_MODE_REUSE)
		if loaded == null or (loaded is Script and not _compiles(loaded)):
			bad.append(path)
		elif loaded is PackedScene:
			var root: Node = loaded.instantiate() if loaded.can_instantiate() else null
			if root == null:
				bad.append(path)
			else:
				root.free()
	print("COGITO-FILE")
	_write({"ok": true, "bad": bad})
	quit(0)


func _compiles(script: Script) -> bool:
	# An abstract script cannot be instantiated and is not wrong for it.
	return script.can_instantiate() or script.is_abstract() if script.has_method("is_abstract") \
			else script.can_instantiate()


# -- set --------------------------------------------------------------------------------


## Godot writes its own file: a value comes out in the form the editor reads, and an input
## action, which holds whole events, is nothing to write by hand.
func _configure() -> void:
	var said: Array = []
	var settings: Dictionary = job.get("settings", {})
	for path: String in settings:
		var value: Variant = settings[path]
		if value == null:
			ProjectSettings.clear(path)
			continue
		if ProjectSettings.has_setting(path):
			var now: Variant = ProjectSettings.get_setting(path)
			# JSON has one kind of number.
			if now is int and value is float:
				value = int(value)
			elif now != null and typeof(now) != typeof(value) and value is String:
				var read: Variant = str_to_var(value)
				if typeof(read) == typeof(now):
					value = read
				elif now is not StringName and now is not NodePath:
					said.append("%s takes %s, not text" % [path, type_string(typeof(now))])
					continue
		elif not (path.begins_with("autoload/") or path.begins_with("layer_names/")
				or path.begins_with("global_group/") or path.begins_with("editor/")
				or job.get("new", false)):
			said.append("%s is not a setting this Godot has" % path)
			continue
		elif value is float and value == floorf(value):
			value = int(value)
		ProjectSettings.set_setting(path, value)
	var controls: Dictionary = job.get("controls", {})
	for action: String in controls:
		var made: Array = []
		for key: Variant in controls[action]:
			var event := _control(str(key))
			if event == null:
				said.append("%s: no key, button or stick is called `%s`" % [action, key])
			else:
				made.append(event)
		ProjectSettings.set_setting("input/" + action, {"deadzone": 0.2, "events": made})
	var failed := OK if not said.is_empty() else ProjectSettings.save()
	_write({"ok": said.is_empty() and failed == OK, "said": said,
		"error": "" if failed == OK else error_string(failed)})
	quit(0)


const PAD_BUTTONS := {
	"a": JOY_BUTTON_A, "b": JOY_BUTTON_B, "x": JOY_BUTTON_X, "y": JOY_BUTTON_Y,
	"start": JOY_BUTTON_START, "back": JOY_BUTTON_BACK,
	"l1": JOY_BUTTON_LEFT_SHOULDER, "r1": JOY_BUTTON_RIGHT_SHOULDER,
	"up": JOY_BUTTON_DPAD_UP, "down": JOY_BUTTON_DPAD_DOWN,
	"left": JOY_BUTTON_DPAD_LEFT, "right": JOY_BUTTON_DPAD_RIGHT,
}
const PAD_STICKS := {
	"stick_left": [JOY_AXIS_LEFT_X, -1.0], "stick_right": [JOY_AXIS_LEFT_X, 1.0],
	"stick_up": [JOY_AXIS_LEFT_Y, -1.0], "stick_down": [JOY_AXIS_LEFT_Y, 1.0],
}
const MOUSE_BUTTONS := {
	"left": MOUSE_BUTTON_LEFT, "right": MOUSE_BUTTON_RIGHT, "middle": MOUSE_BUTTON_MIDDLE,
}


## `Space`, `W`, `mouse:left`, `pad:a` or `pad:stick_left` as the event Godot keeps.
func _control(called: String) -> InputEvent:
	var kind := called.get_slice(":", 0).to_lower()
	var rest := called.get_slice(":", 1).to_lower()
	if kind == "pad" and PAD_BUTTONS.has(rest):
		var button := InputEventJoypadButton.new()
		button.button_index = PAD_BUTTONS[rest]
		button.device = -1
		return button
	if kind == "pad" and PAD_STICKS.has(rest):
		var stick := InputEventJoypadMotion.new()
		stick.axis = PAD_STICKS[rest][0]
		stick.axis_value = PAD_STICKS[rest][1]
		stick.device = -1
		return stick
	if kind == "mouse" and MOUSE_BUTTONS.has(rest):
		var click := InputEventMouseButton.new()
		click.button_index = MOUSE_BUTTONS[rest]
		click.device = -1
		return click
	var code := OS.find_keycode_from_string(called)
	if code == KEY_NONE:
		return null
	var key := InputEventKey.new()
	# The key's place on the board, so WASD stays a square on any layout.
	key.physical_keycode = code
	key.device = -1
	return key


# -- play -------------------------------------------------------------------------------


func _play() -> void:
	var path: String = job["scene"]
	var packed := load(path) as PackedScene
	var scene: Node = packed.instantiate() if packed != null else null
	if scene == null:
		_write({"ok": false, "error": "the scene %s could not be loaded" % path})
		quit(1)
		return
	for step: Dictionary in job.get("inputs", []):
		_plan(step)
	events.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return a.at < b.at)
	pictures = job.get("pictures", [])
	if DisplayServer.get_name() == "headless":
		# With no window the game's is 100x100, and a layout or a click would land elsewhere.
		root.size = Vector2i(
			ProjectSettings.get_setting("display/window/size/viewport_width"),
			ProjectSettings.get_setting("display/window/size/viewport_height"))
	root.add_child(scene)
	current_scene = scene


## One input the job names becomes the press and the release Godot sees.
func _plan(step: Dictionary) -> void:
	var at := float(step.get("at", 0.0))
	var until := at + maxf(float(step.get("for", 0.1)), 0.02)
	if step.has("action"):
		if not InputMap.has_action(step.action):
			printerr("COGITO-INPUT no input action is called ", step.action)
			return
		for pressed: bool in [true, false]:
			var event := InputEventAction.new()
			event.action = step.action
			event.pressed = pressed
			events.append({"at": at if pressed else until, "event": event})
	elif step.has("key"):
		var code := OS.find_keycode_from_string(step.key)
		if code == KEY_NONE:
			printerr("COGITO-INPUT no key is called ", step.key)
			return
		for pressed: bool in [true, false]:
			var event := InputEventKey.new()
			event.keycode = code
			event.physical_keycode = code
			event.unicode = step.key.to_lower().unicode_at(0) if step.key.length() == 1 else 0
			event.pressed = pressed
			events.append({"at": at if pressed else until, "event": event})
	elif step.has("click"):
		var place := Vector2(step.click[0], step.click[1])
		var motion := InputEventMouseMotion.new()
		motion.position = place
		events.append({"at": at, "event": motion})
		for pressed: bool in [true, false]:
			var event := InputEventMouseButton.new()
			event.button_index = MOUSE_BUTTON_RIGHT if step.get("button") == "right" \
					else MOUSE_BUTTON_LEFT
			event.button_mask = (1 << (event.button_index - 1)) if pressed else 0
			event.position = place
			event.pressed = pressed
			events.append({"at": at + 0.02 if pressed else until + 0.02, "event": event})


func _process(delta: float) -> bool:
	if job.get("action") != "play" or ended:
		return false
	if frames == 0:
		first_tree = _tree()
	clock += delta
	frames += 1
	while not events.is_empty() and events[0].at <= clock:
		var event: InputEvent = events.pop_front().event
		if event is InputEventMouse:
			# Asked for where the game draws it; sent where that is in the window.
			event.position = root.get_final_transform() * event.position
			event.global_position = event.position
		Input.parse_input_event(event)
	if not pictures.is_empty() and pictures[0].at <= clock and not drawing:
		_picture(pictures.pop_front())
	if clock >= float(job["seconds"]) and not drawing and pictures.is_empty():
		ended = true
		_finish("")
	return false


func _picture(wanted: Dictionary) -> void:
	drawing = true
	await RenderingServer.frame_post_draw
	var image := root.get_texture().get_image()
	if image != null and not image.is_empty():
		image.save_png(str(job["folder"]).path_join(wanted.name))
	drawing = false


func _finish(why: String) -> void:
	_write({
		"ok": true, "seconds": clock, "frames": frames, "why": why,
		"scene": current_scene.scene_file_path if current_scene != null else "",
		"first": first_tree, "tree": _tree(),
	})
	quit(0)


## The game calling `quit()` ends the run before its time: its state is kept too.
func _finalize() -> void:
	if job.get("action") == "play" and not ended and frames > 0:
		_write({"ok": true, "seconds": clock, "frames": frames, "why": "quit", "scene": "",
			"first": [], "tree": []})


# -- what the game looks like, as text --------------------------------------------------


func _tree() -> Array:
	var rows: Array = []
	for child in root.get_children():
		_describe(child, 0, rows)
	return rows


func _describe(node: Node, depth: int, rows: Array) -> void:
	if rows.size() >= MAX_NODES:
		return
	var row := {"depth": depth, "name": str(node.name), "type": node.get_class()}
	if node is Node2D or node is Control or node is Node3D:
		row["at"] = _short(node.global_position)
		row["local"] = _short(node.position)
	if node is CanvasItem or node is Node3D:
		if not node.visible:
			row["hidden"] = true
	if node is Control:
		row["size"] = _short(node.size)
	if "text" in node and node.text is String and node.text != "":
		row["text"] = node.text.left(TEXT)
	if node is CharacterBody2D or node is CharacterBody3D:
		row["velocity"] = _short(node.velocity)
	elif node is RigidBody2D or node is RigidBody3D:
		row["velocity"] = _short(node.linear_velocity)
	var script: Script = node.get_script()
	if script != null:
		row["script"] = script.resource_path
		var values := {}
		for property in script.get_script_property_list():
			if values.size() >= MAX_VARS:
				break
			if not property.usage & PROPERTY_USAGE_SCRIPT_VARIABLE:
				continue
			var value: Variant = node.get(property.name)
			if value is Object or value is Callable or value is Signal or value is RID:
				continue
			values[property.name] = _short(value)
		if not values.is_empty():
			row["vars"] = values
	rows.append(row)
	for child in node.get_children():
		_describe(child, depth + 1, rows)


func _short(value: Variant) -> String:
	if value is float:
		return str(snappedf(value, 0.01))
	if value is Vector2:
		return str(value.snapped(Vector2(0.1, 0.1)))
	if value is Vector3:
		return str(value.snapped(Vector3(0.01, 0.01, 0.01)))
	return var_to_str(value).left(TEXT) if value is String else str(value).left(TEXT)


func _write(data: Dictionary) -> void:
	var file := FileAccess.open(job["result"], FileAccess.WRITE)
	if file != null:
		file.store_string(JSON.stringify(data))
