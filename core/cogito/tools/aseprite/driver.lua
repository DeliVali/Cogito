-- Cogito's driver for Aseprite. It runs inside the program, under `aseprite -b --script`
-- or from Cogito's extension in the open window, and executes one job: open or create a
-- sprite, run steps on it, save it, and report what the sprite now is, with its pixels.
-- The job and the report are JSON (`tools/aseprite/job.py` writes one and reads the other).
--
-- A step that cannot run raises a message written for the model: what was wrong and what
-- to send instead. Nothing is saved after a failed step.
--
-- Drawing is done here, pixel by pixel on a copy of each cel that covers the canvas and
-- whatever the cel has outside it, and never through `app.useTool`: a tool draws with the
-- brush, ink, symmetry and selection the person last used in the window, and the same
-- step must draw the same pixels there and in batch mode. Coordinates are canvas
-- coordinates whatever the cel's own offset.
--
-- Checked against Aseprite 1.3.18.6 (API 41) on 2026-12-01.

local D = { version = 1 }

local SYMBOLS = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
local io_open = io.open
local pc = app.pixelColor

-- The most a step may make: a canvas side, and width x height x frames x layers in cel
-- pixels, counted also where the cels reach past the canvas. `job.MAX_SIDE` and
-- `job.MAX_CEL_PIXELS` are the same numbers; these enforce them.
local MAX_SIDE = 2048
local MAX_CEL_PIXELS = MAX_SIDE * MAX_SIDE * 16
-- An Aseprite file keeps a cel's left and top in 16 bits, -32768 to 32767, and its width
-- and height in 16 bits too, at most 65535. Aseprite 1.3.18.6 saves a cel placed past that
-- in the wrong place (one at x -32769 comes back at 32767), and a larger one cut to its
-- size modulo 65536, or not at all when that is 0.
local CEL_PLACE = 32768
local CEL_SIDE = 65535
-- What a refusal over a cel past the canvas says to do.
local TRIM = 'What is outside the canvas can be dropped first: {"op": "command", "name": '
  .. '"CanvasSize", "params": {"trimOutside": true}}.'

-- The commands a job may run through the `command` step: the ones that change the
-- sprite and nothing else. A list of what is allowed, not of what is refused: Aseprite
-- finds a command whatever the case of its name (`runscript`, `savefilecopyas`), new
-- commands arrive with new versions, and this step also runs in the person's window,
-- where nothing confines it. `reference.OP_COMMANDS` is the same list.
local COMMANDS = {}
for _, name in ipairs({
  "AutocropSprite", "BackgroundFromLayer", "BrightnessContrast", "CanvasSize", "CelOpacity",
  "ChangePixelFormat", "ClearCel", "ColorCurve", "ColorQuantization", "ConvolutionMatrix",
  "CropSprite", "DeselectMask", "Despeckle", "DuplicateLayer", "Fill", "FlattenLayers", "Flip",
  "HueSaturation", "InvertColor", "InvertMask", "LayerFromBackground", "LayerOpacity",
  "LinkCels", "MaskAll", "MaskByColor", "MergeDownLayer", "ModifySelection", "MoveMask",
  "NewFrame", "Outline", "PaletteSize", "RemoveFrame", "RemoveLayer", "ReplaceColor",
  "ReverseFrames", "Rotate", "SpriteSize", "Stroke", "UnlinkCel",
}) do
  COMMANDS[name:lower()] = name
end

-- The commands that act on the whole sprite, a whole layer or the selection, never on
-- one frame: a step runs them once, whatever frames it names. Run once a frame, a resize
-- compounds (scale 2 on 10 frames is 1024) and four turns of 90 are none. Flip and
-- Rotate act on the whole sprite too, unless their target is "mask".
local WHOLE = {}
for _, name in ipairs({
  "AutocropSprite", "BackgroundFromLayer", "CanvasSize", "ChangePixelFormat", "CropSprite",
  "DeselectMask", "DuplicateLayer", "FlattenLayers", "InvertMask", "LayerFromBackground",
  "LayerOpacity", "MaskAll", "MergeDownLayer", "ModifySelection", "RemoveLayer",
  "ReverseFrames", "SpriteSize",
}) do
  WHOLE[name] = true
end

-- Commands a script run without a sandbox does not get: they write, run or open files,
-- or reach outside the program. Matched without case.
local FILE_COMMANDS = {}
for _, name in ipairs({
  "SaveFile", "SaveFileAs", "SaveFileCopyAs", "ExportSpriteSheet", "ExportTileset",
  "RepeatLastExport", "SavePalette", "SaveMask", "RunScript", "OpenInFolder", "OpenWithApp",
  "OpenScriptFolder", "OpenBrowser", "Launch", "Screenshot", "Options", "DeveloperConsole",
  "Debugger", "Exit", "ImportSpriteSheet",
}) do
  FILE_COMMANDS[name:lower()] = true
end

local BLENDS = {
  "normal", "darken", "multiply", "color_burn", "lighten", "screen", "color_dodge",
  "addition", "overlay", "soft_light", "hard_light", "difference", "exclusion", "subtract",
  "divide", "hsl_hue", "hsl_saturation", "hsl_color", "hsl_luminosity",
}
local DIRECTIONS = {
  forward = AniDir.FORWARD, reverse = AniDir.REVERSE, pingpong = AniDir.PING_PONG,
  pingpong_reverse = AniDir.PING_PONG_REVERSE,
}

-- ---------------------------------------------------------------------------------- JSON
-- Aseprite's own `json.decode` returns userdata and every number as a float, so the
-- driver reads and writes JSON itself.

local ARRAY = {}

local function array(t)
  return setmetatable(t or {}, ARRAY)
end

local ESCAPES = { b = "\b", f = "\f", n = "\n", r = "\r", t = "\t" }

local function json_decode(text)
  local pos = 1
  local value

  local function skip()
    pos = text:find("[^ \t\r\n]", pos) or (#text + 1)
  end

  local function str()
    local out, i = {}, pos + 1
    while true do
      local j = text:find('["\\]', i)
      if not j then error("the job is not JSON: a string does not end") end
      out[#out + 1] = text:sub(i, j - 1)
      if text:sub(j, j) == '"' then
        pos = j + 1
        return table.concat(out)
      end
      local e = text:sub(j + 1, j + 1)
      if e == "u" then
        local code = tonumber(text:sub(j + 2, j + 5), 16)
        i = j + 6
        if code >= 0xD800 and code <= 0xDBFF and text:sub(i, i + 1) == "\\u" then
          local low = tonumber(text:sub(i + 2, i + 5), 16)
          code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
          i = i + 6
        end
        out[#out + 1] = utf8.char(code)
      else
        out[#out + 1] = ESCAPES[e] or e
        i = j + 2
      end
    end
  end

  function value()
    skip()
    local c = text:sub(pos, pos)
    if c == "{" then
      local obj = {}
      pos = pos + 1
      skip()
      if text:sub(pos, pos) == "}" then
        pos = pos + 1
        return obj
      end
      while true do
        skip()
        local key = str()
        skip()
        pos = pos + 1
        obj[key] = value()
        skip()
        local d = text:sub(pos, pos)
        pos = pos + 1
        if d == "}" then return obj end
        if d ~= "," then error("the job is not JSON: an object is not closed") end
      end
    elseif c == "[" then
      local arr = array()
      pos = pos + 1
      skip()
      if text:sub(pos, pos) == "]" then
        pos = pos + 1
        return arr
      end
      while true do
        arr[#arr + 1] = value()
        skip()
        local d = text:sub(pos, pos)
        pos = pos + 1
        if d == "]" then return arr end
        if d ~= "," then error("the job is not JSON: a list is not closed") end
      end
    elseif c == '"' then
      return str()
    elseif text:sub(pos, pos + 3) == "true" then
      pos = pos + 4
      return true
    elseif text:sub(pos, pos + 4) == "false" then
      pos = pos + 5
      return false
    elseif text:sub(pos, pos + 3) == "null" then
      pos = pos + 4
      return nil
    end
    local number = text:match("^-?%d+%.?%d*[eE]?[+-]?%d*", pos)
    if not number or number == "" then error("the job is not JSON near byte " .. pos) end
    pos = pos + #number
    local n = tonumber(number)
    -- A whole number as an integer. Aseprite's Lua floors a float to make one (3.5 gives
    -- 3), so only a number that is whole stays one.
    local whole = math.tointeger(n)
    if whole and whole == n then return whole end
    return n
  end

  return value()
end

local function json_string(s)
  return '"' .. s:gsub('[%c"\\]', function(c)
    if c == '"' then return '\\"' end
    if c == "\\" then return "\\\\" end
    if c == "\n" then return "\\n" end
    return string.format("\\u%04x", c:byte())
  end) .. '"'
end

local function json_encode(v)
  local kind = type(v)
  if kind == "nil" then return "null" end
  if kind == "boolean" then return v and "true" or "false" end
  if kind == "number" then
    if v ~= v or v == math.huge or v == -math.huge then return "null" end
    if math.type(v) == "integer" then return string.format("%d", v) end
    if v == math.floor(v) and math.abs(v) < 2 ^ 53 then return string.format("%d", math.floor(v)) end
    return string.format("%.17g", v)
  end
  if kind == "string" then return json_string(v) end
  if kind ~= "table" then return json_string(tostring(v)) end
  local parts = {}
  if getmetatable(v) == ARRAY or #v > 0 then
    for i = 1, #v do parts[i] = json_encode(v[i]) end
    return "[" .. table.concat(parts, ",") .. "]"
  end
  local keys = {}
  for key in pairs(v) do keys[#keys + 1] = tostring(key) end
  table.sort(keys)
  for i, key in ipairs(keys) do parts[i] = json_string(key) .. ":" .. json_encode(v[key]) end
  return "{" .. table.concat(parts, ",") .. "}"
end

D.json_decode, D.json_encode, D.array = json_decode, json_encode, array

-- ------------------------------------------------------------------------------- helpers

-- A message for the model. Raised as a table so it is told apart from a fault here.
local function fail(message, ...)
  if select("#", ...) > 0 then message = message:format(...) end
  error({ cogito = message }, 0)
end

local function mode_name(color_mode)
  if color_mode == ColorMode.RGB then return "rgb" end
  if color_mode == ColorMode.GRAY then return "gray" end
  if color_mode == ColorMode.INDEXED then return "indexed" end
  return "tilemap"
end

-- Bytes a pixel takes in an image of each colour mode.
local PIXEL_SIZE = { [ColorMode.RGB] = 4, [ColorMode.GRAY] = 2, [ColorMode.INDEXED] = 1 }

local function mode_value(name)
  if name == "rgb" then return ColorMode.RGB end
  if name == "gray" or name == "grayscale" then return ColorMode.GRAY end
  if name == "indexed" then return ColorMode.INDEXED end
  fail("`mode` is rgb, indexed or gray; got `%s`", tostring(name))
end

local function hex_of(c)
  if c.alpha == 255 then return string.format("#%02x%02x%02x", c.red, c.green, c.blue) end
  return string.format("#%02x%02x%02x%02x", c.red, c.green, c.blue, c.alpha)
end

local function rect_of(v, what)
  if type(v) ~= "table" or #v ~= 4 then fail("%s is [x, y, width, height]", what) end
  return Rectangle(v[1], v[2], v[3], v[4])
end

-- Every layer, top first as the timeline shows them, with its path through its groups.
local function layer_list(spr)
  local out = {}
  local function walk(layers, prefix, depth)
    for i = #layers, 1, -1 do
      local layer = layers[i]
      local path = prefix .. layer.name
      out[#out + 1] = { layer = layer, path = path, depth = depth }
      if layer.isGroup then walk(layer.layers, path .. "/", depth + 1) end
    end
  end
  walk(spr.layers, "", 0)
  return out
end

local function layer_names(spr)
  local names = {}
  for _, entry in ipairs(layer_list(spr)) do names[#names + 1] = "`" .. entry.path .. "`" end
  if #names == 0 then return "(none)" end
  return table.concat(names, ", ")
end

local function find_layer(spr, name, optional)
  local all = layer_list(spr)
  for _, entry in ipairs(all) do
    if entry.path == name then return entry.layer end
  end
  local hits = {}
  for _, entry in ipairs(all) do
    if entry.layer.name == name then hits[#hits + 1] = entry end
  end
  if #hits == 1 then return hits[1].layer end
  if #hits > 1 then
    local paths = {}
    for _, entry in ipairs(hits) do paths[#paths + 1] = "`" .. entry.path .. "`" end
    fail("%d layers are named `%s`: %s. Name one by its path.", #hits, name, table.concat(paths, ", "))
  end
  if optional then return nil end
  fail("there is no layer `%s`. The layers are: %s.", name, layer_names(spr))
end

local function layer_index(spr, layer)
  for i, entry in ipairs(layer_list(spr)) do
    if entry.layer == layer then return i end
  end
  return 0
end

local function drawable(layer)
  return layer.isImage and not layer.isTilemap and not layer.isReference
end

local function kind_of(layer)
  if layer.isGroup then return "group" end
  if layer.isTilemap then return "tilemap" end
  if layer.isReference then return "reference" end
  return "image"
end

-- ------------------------------------------------------------------------------- colours

local function transparent(ctx)
  if ctx.mode == "indexed" then return ctx.spr.transparentColor end
  return 0
end

-- A colour of the job, `{rgba = {r, g, b, a}}` or `{index = n}`, as this sprite's pixel.
local function pixel(ctx, color)
  local spr = ctx.spr
  local palette = spr.palettes[1]
  if type(color) ~= "table" then fail("a colour is missing") end
  if color.index ~= nil then
    if color.index >= #palette then
      fail(
        "the colour `%s` is palette entry %d, but the palette has %d colours (entries 0 to %d)",
        tostring(color.symbol or color.index), color.index, #palette, #palette - 1
      )
    end
    if ctx.mode == "indexed" then return color.index end
    local c = palette:getColor(color.index)
    if c.alpha == 0 then return 0 end
    if ctx.mode == "gray" then return pc.graya(math.floor(c.gray), c.alpha) end
    return pc.rgba(c.red, c.green, c.blue, c.alpha)
  end
  local r, g, b, a = color.rgba[1], color.rgba[2], color.rgba[3], color.rgba[4]
  if a == 0 then return transparent(ctx) end
  if ctx.mode == "rgb" then return pc.rgba(r, g, b, a) end
  if ctx.mode == "gray" then return pc.graya((r * 299 + g * 587 + b * 114) // 1000, a) end
  for i = 0, #palette - 1 do
    local c = palette:getColor(i)
    if c.red == r and c.green == g and c.blue == b and c.alpha == a then return i end
  end
  fail(
    "this sprite is indexed and %s is not in its palette. Add it first with "
      .. '{"op": "palette", "add": ["%s"]}, or use a palette symbol.',
    color.text or "that colour", color.text or "#rrggbb"
  )
end

-- A colour for a command's parameter.
local function color_object(ctx, color)
  if color.index ~= nil then return Color{ index = color.index } end
  return Color{ r = color.rgba[1], g = color.rgba[2], b = color.rgba[3], a = color.rgba[4] }
end

-- symbol -> pixel for the palette as it is now.
local function symbol_table(ctx)
  if ctx.symbols then return ctx.symbols end
  local palette = ctx.spr.palettes[1]
  local map = { ["."] = transparent(ctx) }
  for i = 1, math.min(#SYMBOLS, #palette) do
    map[SYMBOLS:sub(i, i)] = pixel(ctx, { index = i - 1 })
  end
  ctx.symbols = map
  return map
end

local function symbol_pixel(ctx, symbol, row)
  local value = symbol_table(ctx)[symbol]
  if value == nil then
    local size = #ctx.spr.palettes[1]
    local last = SYMBOLS:sub(math.min(size, #SYMBOLS), math.min(size, #SYMBOLS))
    fail(
      "row %d uses the symbol `%s`, but the palette has %d colours (symbols 0 to %s; `.` is "
        .. "transparent). Add the colour with the palette op, or use a symbol the palette has.",
      row, symbol, size, last
    )
  end
  return value
end

-- ------------------------------------------------------------------------- working images

-- An empty image in this sprite's pixel format.
local function blank(ctx, width, height)
  local image = Image(ImageSpec{
    width = width, height = height, colorMode = ctx.spr.colorMode,
    transparentColor = ctx.spr.transparentColor,
  })
  image:clear()
  return image
end

-- The working images a job holds until `flush` are held to MAX_CEL_PIXELS together where
-- they are larger than the canvas, as a cel outside it makes them. Images the size of the
-- canvas are let be. Called before a working image of width x height is made, in place
-- of one of `freed` pixels, with `count` working images held then.
local function hold(ctx, width, height, freed, count)
  local w, h = ctx.spr.width, ctx.spr.height
  ctx.held = ctx.held + width * height - freed
  if ctx.held > MAX_CEL_PIXELS and ctx.held > count * w * h then
    fail("the cels this step works on take %d pixels with what they have outside the %dx%d "
      .. "canvas, and a job works on at most %d at once: name fewer frames. " .. TRIM,
      ctx.held, w, h, MAX_CEL_PIXELS)
  end
end

-- The copy of one cel that steps draw on: the canvas and whatever the cel has outside
-- it, with the image's top left at canvas (w.x, w.y). Written back by `flush`.
local function work(ctx, layer, frame)
  local key = layer_index(ctx.spr, layer) .. ":" .. frame
  local w = ctx.work[key]
  if not w then
    local area = Rectangle(0, 0, ctx.spr.width, ctx.spr.height)
    local cel = layer:cel(frame)
    if cel then area = area:union(cel.bounds) end
    hold(ctx, area.width, area.height, 0, #ctx.order + 1)
    local image = blank(ctx, area.width, area.height)
    if cel then
      image:drawImage(cel.image, Point(cel.position.x - area.x, cel.position.y - area.y))
    end
    w = { layer = layer, frame = frame, image = image, x = area.x, y = area.y, dirty = false }
    ctx.work[key] = w
    ctx.order[#ctx.order + 1] = key
  end
  return w
end

-- The canvas, in a working image's own coordinates.
local function canvas_of(ctx, w)
  return Rectangle(-w.x, -w.y, ctx.spr.width, ctx.spr.height)
end

local function just_canvas(ctx, w)
  return w.x == 0 and w.y == 0 and w.image.width == ctx.spr.width
    and w.image.height == ctx.spr.height
end

-- Whether a working image has pixels outside the canvas.
local function beyond(ctx, w)
  if just_canvas(ctx, w) then return false end
  local rest = w.image:clone()
  rest:clear(canvas_of(ctx, w))
  local r = rest:shrinkBounds()
  return r.width > 0 and r.height > 0
end

local function touch(ctx, w)
  w.dirty = true
  w.box = nil
  ctx.touched[w.frame] = true
  ctx.changed = true
end

-- Write every drawn image back to its cel, shrunk to its content as Aseprite keeps cels.
-- A background's cel is the canvas.
local function flush(ctx)
  for _, key in ipairs(ctx.order) do
    local w = ctx.work[key]
    if w.dirty then
      local cel = w.layer:cel(w.frame)
      if w.layer.isBackground then
        local image = w.image
        if not just_canvas(ctx, w) then image = Image(image, canvas_of(ctx, w)) end
        if cel then
          cel.image = image
          cel.position = Point(0, 0)
        else
          ctx.spr:newCel(w.layer, w.frame, image, Point(0, 0))
        end
      else
        local r = w.image:shrinkBounds()
        if r.width == 0 or r.height == 0 then
          if cel then ctx.spr:deleteCel(cel) end
        else
          local part = w.image
          if r.width ~= part.width or r.height ~= part.height then part = Image(w.image, r) end
          local at = Point(w.x + r.x, w.y + r.y)
          if cel then
            cel.image = part
            cel.position = at
          else
            ctx.spr:newCel(w.layer, w.frame, part, at)
          end
        end
      end
    end
  end
  ctx.work, ctx.order, ctx.held = {}, {}, 0
end

local function default_layer(ctx)
  for _, entry in ipairs(layer_list(ctx.spr)) do
    if drawable(entry.layer) then return entry.layer end
  end
  fail("the sprite has no image layer to draw on. Add one: {\"op\": \"layer\", \"name\": \"...\"}.")
end

-- The frames a step names: a list, "all", or none (the current frame). Each frame once,
-- in the order named: a step acts on every frame of the list, and one named twice would
-- be moved or flipped twice, or have the frame after it removed with it.
local function frames_of(ctx, step)
  local count = #ctx.spr.frames
  local given = step.frame
  if given == nil then return { ctx.frame } end
  if given == "all" then
    local all = {}
    for i = 1, count do all[i] = i end
    return all
  end
  if type(given) == "number" then given = { given } end
  local named, out = {}, {}
  for _, n in ipairs(given) do
    if math.type(n) ~= "integer" or n < 1 or n > count then
      fail(
        "frame %s does not exist: the sprite has %d frame%s. Add frames with "
          .. '{"op": "frame"} (empty) or {"op": "frame", "copy": N}.',
        tostring(n), count, count == 1 and "" or "s"
      )
    end
    if not named[n] then
      named[n] = true
      out[#out + 1] = n
    end
  end
  return out
end

-- The layer and frames a drawing step works on. A step that names none uses the last
-- named, so a run of steps names them once: the same layer and the same frames, all of
-- them after a list or "all" (`ctx.frames`; nil while the steps are on one frame).
local function targets(ctx, step)
  if step.layer ~= nil then ctx.layer = find_layer(ctx.spr, step.layer) end
  if ctx.layer == nil then ctx.layer = default_layer(ctx) end
  if not drawable(ctx.layer) then
    fail("the layer `%s` is a %s; drawing steps need an image layer.", ctx.layer.name, kind_of(ctx.layer))
  end
  local frames = step.frame == nil and ctx.frames or frames_of(ctx, step)
  ctx.frames, ctx.frame = frames, frames[#frames]
  local out = {}
  for i, frame in ipairs(frames) do out[i] = work(ctx, ctx.layer, frame) end
  return out
end

local function inside(ctx, x, y)
  return x >= 0 and y >= 0 and x < ctx.spr.width and y < ctx.spr.height
end

local function put(ctx, w, x, y, value)
  if inside(ctx, x, y) then
    w.image:drawPixel(x - w.x, y - w.y, value)
    return true
  end
  return false
end

local function note(ctx, message, ...)
  if select("#", ...) > 0 then message = message:format(...) end
  ctx.notes[#ctx.notes + 1] = message
end

-- Rows of symbols at (x, y). `skip` leaves the pixels under a `.` as they are.
local function draw_rows(ctx, w, rows, x, y, skip)
  local width, height = ctx.spr.width, ctx.spr.height
  if ctx.mode == "gray" then
    fail(
      "this sprite is grayscale, which has no palette for symbols to name. Draw with ops and "
        .. '`#rrggbb` greys, or make it rgb first: {"op": "color_mode", "mode": "rgb"}.'
    )
  end
  local clear = ctx.mode == "indexed" and not w.layer.isBackground and ctx.spr.transparentColor or nil
  if clear and clear < #SYMBOLS then clear = SYMBOLS:sub(clear + 1, clear + 1) else clear = nil end
  local wide = 0
  for _, row in ipairs(rows) do wide = math.max(wide, #row) end
  if x < 0 or y < 0 or x + wide > width or y + #rows > height then
    fail(
      "the rows are %dx%d at (%d, %d), which does not fit the %dx%d canvas. Send at most %d "
        .. "symbols a row and %d rows from there, or enlarge the canvas with the canvas op.",
      wide, #rows, x, y, width, height, math.max(width - x, 0), math.max(height - y, 0)
    )
  end
  for r, row in ipairs(rows) do
    for c = 1, #row do
      local symbol = row:sub(c, c)
      if not (skip and symbol == ".") then
        w.image:drawPixel(x + c - 1 - w.x, y + r - 1 - w.y, symbol_pixel(ctx, symbol, r))
        if symbol == clear and not ctx.said_clear then
          ctx.said_clear = true
          note(ctx,
            "This sprite is indexed and palette entry `%s` is its transparent colour: the "
              .. "pixels written with `%s` are transparent, like `.`. For that colour as "
              .. "paint, add it again with the palette op and use the new entry's symbol.",
            symbol, symbol)
        end
      end
    end
  end
end

local function line(plot, x0, y0, x1, y1)
  local dx, dy = math.abs(x1 - x0), -math.abs(y1 - y0)
  -- Points are held to -MAX_SIDE..2*MAX_SIDE, so no line is longer than this.
  if dx > 3 * MAX_SIDE or -dy > 3 * MAX_SIDE then
    fail("a line is at most %d pixels long.", 3 * MAX_SIDE + 1)
  end
  local sx, sy = x0 < x1 and 1 or -1, y0 < y1 and 1 or -1
  local err = dx + dy
  while true do
    plot(x0, y0)
    if x0 == x1 and y0 == y1 then return end
    local e2 = 2 * err
    if e2 >= dy then
      err = err + dy
      x0 = x0 + sx
    end
    if e2 <= dx then
      err = err + dx
      y0 = y0 + sy
    end
  end
end

-- The ellipse inside a rectangle (A. Zingl, "A Rasterizing Algorithm for Drawing Curves",
-- 2012). `span(xa, xb, y)` is called for each row's two ends.
local function ellipse(span, x0, y0, x1, y1)
  local a, b = math.abs(x1 - x0), math.abs(y1 - y0)
  local b1 = b & 1
  local dx, dy = 4 * (1 - a) * b * b, 4 * (b1 + 1) * a * a
  local err = dx + dy + b1 * a * a
  if x0 > x1 then
    x0 = x1
    x1 = x1 + a
  end
  if y0 > y1 then y0 = y1 end
  y0 = y0 + (b + 1) // 2
  y1 = y0 - b1
  a = 8 * a * a
  b1 = 8 * b * b
  repeat
    span(x0, x1, y0)
    span(x0, x1, y1)
    local e2 = 2 * err
    if e2 <= dy then
      y0 = y0 + 1
      y1 = y1 - 1
      dy = dy + a
      err = err + dy
    end
    if e2 >= dx or 2 * err > dy then
      x0 = x0 + 1
      x1 = x1 - 1
      dx = dx + b1
      err = err + dx
    end
  until x0 > x1
  while y0 - y1 <= b do
    span(x0 - 1, x1 + 1, y0)
    y0 = y0 + 1
    span(x0 - 1, x1 + 1, y1)
    y1 = y1 - 1
  end
end

local function need_box(step, op)
  for _, key in ipairs({ "x", "y", "w", "h" }) do
    if math.type(step[key]) ~= "integer" then
      fail("`%s` needs whole numbers `x`, `y`, `w` and `h`.", op)
    end
  end
  if step.w < 1 or step.h < 1 then fail("`%s`: `w` and `h` are at least 1.", op) end
  return step.x, step.y, step.w, step.h
end

-- --------------------------------------------------------------------------------- steps

local S = {}

-- A whole cel as rows. A layer that does not exist is made, and frames are added up to
-- the one named, so a new animation is a list of cels.
function S.cel(ctx, step)
  local spr = ctx.spr
  local layer
  if step.layer == nil then
    layer = ctx.layer or default_layer(ctx)
  else
    layer = find_layer(spr, step.layer, true)
  end
  if layer == nil then
    flush(ctx)
    layer = spr:newLayer()
    layer.name = step.layer
    ctx.changed = true
  end
  if not drawable(layer) then
    fail("the layer `%s` is a %s; a cel's rows need an image layer.", layer.name, kind_of(layer))
  end
  local frame = step.frame or 1
  if frame > #spr.frames then
    flush(ctx)
    while #spr.frames < frame do spr:newEmptyFrame() end
  end
  local w = work(ctx, layer, frame)
  -- What the canvas shows of the cel; what it has outside the canvas stays.
  w.image:clear(canvas_of(ctx, w))
  draw_rows(ctx, w, step.rows, step.x or 0, step.y or 0, false)
  touch(ctx, w)
  ctx.layer, ctx.frame, ctx.frames = layer, frame, nil
end

function S.pixels(ctx, step)
  local value = pixel(ctx, step.color)
  local missed = 0
  for _, w in ipairs(targets(ctx, step)) do
    for _, point in ipairs(step.points) do
      if not put(ctx, w, point[1], point[2], value) then missed = missed + 1 end
    end
    touch(ctx, w)
  end
  if missed > 0 then
    note(ctx, "%d point%s of a pixels step fell outside the %dx%d canvas and were not drawn.",
      missed, missed == 1 and "" or "s", ctx.spr.width, ctx.spr.height)
  end
end

function S.line(ctx, step)
  local value = pixel(ctx, step.color)
  for _, w in ipairs(targets(ctx, step)) do
    local plot = function(x, y) put(ctx, w, x, y, value) end
    for i = 1, #step.points - 1 do
      local a, b = step.points[i], step.points[i + 1]
      line(plot, a[1], a[2], b[1], b[2])
    end
    if #step.points == 1 then plot(step.points[1][1], step.points[1][2]) end
    touch(ctx, w)
  end
end

function S.rect(ctx, step)
  local value = pixel(ctx, step.color)
  local x, y, width, height = need_box(step, "rect")
  for _, w in ipairs(targets(ctx, step)) do
    for py = y, y + height - 1 do
      for px = x, x + width - 1 do
        local edge = px == x or py == y or px == x + width - 1 or py == y + height - 1
        if step.fill or edge then put(ctx, w, px, py, value) end
      end
    end
    touch(ctx, w)
  end
end

function S.ellipse(ctx, step)
  local value = pixel(ctx, step.color)
  local x, y, width, height = need_box(step, "ellipse")
  for _, w in ipairs(targets(ctx, step)) do
    ellipse(function(xa, xb, py)
      if step.fill then
        for px = xa, xb do put(ctx, w, px, py, value) end
      else
        put(ctx, w, xa, py, value)
        put(ctx, w, xb, py, value)
      end
    end, x, y, x + width - 1, y + height - 1)
    touch(ctx, w)
  end
end

-- The paint bucket: the area of one colour around (x, y), or with `contiguous` false
-- every pixel of that colour.
function S.fill(ctx, step)
  local value = pixel(ctx, step.color)
  local x, y = step.x, step.y
  if not inside(ctx, x, y) then
    fail("`fill` starts at (%s, %s), outside the %dx%d canvas.", tostring(x), tostring(y), ctx.spr.width, ctx.spr.height)
  end
  local width, height = ctx.spr.width, ctx.spr.height
  for _, w in ipairs(targets(ctx, step)) do
    local image, ox, oy = w.image, w.x, w.y
    local from = image:getPixel(x - ox, y - oy)
    if from ~= value then
      if step.contiguous == false then
        for py = 0, height - 1 do
          for px = 0, width - 1 do
            if image:getPixel(px - ox, py - oy) == from then image:drawPixel(px - ox, py - oy, value) end
          end
        end
      else
        local stack = { x, y }
        while #stack > 0 do
          local py = table.remove(stack)
          local px = table.remove(stack)
          if px >= 0 and py >= 0 and px < width and py < height and image:getPixel(px - ox, py - oy) == from then
            image:drawPixel(px - ox, py - oy, value)
            stack[#stack + 1] = px + 1; stack[#stack + 1] = py
            stack[#stack + 1] = px - 1; stack[#stack + 1] = py
            stack[#stack + 1] = px; stack[#stack + 1] = py + 1
            stack[#stack + 1] = px; stack[#stack + 1] = py - 1
          end
        end
      end
      touch(ctx, w)
    end
  end
end

-- Rows stamped over what is there: a `.` leaves the pixel under it, unless `erase`.
function S.paste(ctx, step)
  for _, w in ipairs(targets(ctx, step)) do
    draw_rows(ctx, w, step.rows, step.x or 0, step.y or 0, not step.erase)
    touch(ctx, w)
  end
end

-- What the canvas shows of the cel, in the box or all of it.
function S.erase(ctx, step)
  for _, w in ipairs(targets(ctx, step)) do
    local area = canvas_of(ctx, w)
    if step.w ~= nil or step.x ~= nil then
      local x, y, width, height = need_box(step, "erase")
      area = area:intersect(Rectangle(x - w.x, y - w.y, width, height))
    end
    if area.width > 0 and area.height > 0 then w.image:clear(area) end
    touch(ctx, w)
  end
end

function S.replace(ctx, step)
  local from, to = pixel(ctx, step.from), pixel(ctx, step.to)
  local count = 0
  for _, w in ipairs(targets(ctx, step)) do
    local image, area = w.image, canvas_of(ctx, w)
    for py = area.y, area.y + area.height - 1 do
      for px = area.x, area.x + area.width - 1 do
        if image:getPixel(px, py) == from then
          image:drawPixel(px, py, to)
          count = count + 1
        end
      end
    end
    touch(ctx, w)
  end
  if count == 0 then
    note(ctx, "A replace step found no pixel of the colour it was to replace on that layer.")
  end
end

-- The whole cel moved, what it has outside the canvas too. What leaves the canvas and the
-- cel's own area is dropped.
function S.move(ctx, step)
  local dx, dy = step.dx or 0, step.dy or 0
  local dropped = false
  for _, w in ipairs(targets(ctx, step)) do
    local image = w.image
    local r = image:shrinkBounds()
    if r.width > 0 and r.height > 0 and (r.x + dx < 0 or r.y + dy < 0
        or r.x + r.width + dx > image.width or r.y + r.height + dy > image.height) then
      dropped = true
    end
    local moved = blank(ctx, image.width, image.height)
    moved:drawImage(image, Point(dx, dy))
    w.image = moved
    touch(ctx, w)
  end
  if dropped then
    note(ctx, "A move pushed pixels of layer `%s` past the edge of the canvas (or of the cel, "
      .. "where it reaches outside the canvas); those pixels were dropped.", ctx.layer.name)
  end
end

-- The whole cel mirrored about the canvas's middle: the working image flipped and put
-- where its mirror falls, so what the cel has outside the canvas stays, at the same size.
function S.flip(ctx, step)
  local vertical = step.direction == "vertical"
  local kind = vertical and FlipType.VERTICAL or FlipType.HORIZONTAL
  for _, w in ipairs(targets(ctx, step)) do
    w.image:flip(kind)
    if vertical then
      w.y = ctx.spr.height - (w.y + w.image.height)
    else
      w.x = ctx.spr.width - (w.x + w.image.width)
    end
    touch(ctx, w)
  end
end

-- A one-pixel outline around what is drawn: each empty pixel beside a drawn one.
function S.outline(ctx, step)
  local value = pixel(ctx, step.color)
  local empty = transparent(ctx)
  local width, height = ctx.spr.width, ctx.spr.height
  for _, w in ipairs(targets(ctx, step)) do
    local image, ox, oy = w.image, w.x, w.y
    local marks = {}
    local function drawn(px, py)
      return px >= 0 and py >= 0 and px < width and py < height and image:getPixel(px - ox, py - oy) ~= empty
    end
    for py = 0, height - 1 do
      for px = 0, width - 1 do
        if image:getPixel(px - ox, py - oy) == empty then
          local near = drawn(px - 1, py) or drawn(px + 1, py) or drawn(px, py - 1) or drawn(px, py + 1)
          if not near and step.corners then
            near = drawn(px - 1, py - 1) or drawn(px + 1, py - 1) or drawn(px - 1, py + 1) or drawn(px + 1, py + 1)
          end
          if near then marks[#marks + 1] = { px, py } end
        end
      end
    end
    for _, mark in ipairs(marks) do image:drawPixel(mark[1] - ox, mark[2] - oy, value) end
    touch(ctx, w)
  end
end

-- One cel copied to another place: the usual way to start a frame from the one before.
function S.copy(ctx, step)
  local spr = ctx.spr
  local from = step.from or {}
  local source_layer = from.layer and find_layer(spr, from.layer) or ctx.layer or default_layer(ctx)
  local source_frame = from.frame or ctx.frame
  if source_frame < 1 or source_frame > #spr.frames then
    fail("`copy` reads frame %d, but the sprite has %d frames.", source_frame, #spr.frames)
  end
  local origin = work(ctx, source_layer, source_frame)
  local source, x, y = origin.image:clone(), origin.x, origin.y
  local first = true
  ctx.layer = step.layer and find_layer(spr, step.layer) or source_layer
  for _, w in ipairs(targets(ctx, { layer = step.layer, frame = step.frame })) do
    if w ~= origin and beyond(ctx, w) then
      note(ctx, "The copy replaced the pixels outside the canvas that layer `%s` had on frame %d.",
        w.layer.name, w.frame)
    end
    hold(ctx, source.width, source.height, w.image.width * w.image.height, #ctx.order)
    w.image = first and source or source:clone()
    w.x, w.y = x, y
    first = false
    touch(ctx, w)
  end
end

-- A layer made or changed by name.
function S.layer(ctx, step)
  flush(ctx)
  local spr = ctx.spr
  local layer = find_layer(spr, step.name, true)
  if layer == nil then
    if step.kind == "group" then layer = spr:newGroup() else layer = spr:newLayer() end
    layer.name = step.name
  end
  if step.rename ~= nil then layer.name = step.rename end
  if step.opacity ~= nil then layer.opacity = step.opacity end
  if step.visible ~= nil then layer.isVisible = step.visible end
  if step.blend ~= nil then
    local value = BlendMode[step.blend:upper()]
    if value == nil then fail("`blend` is one of: %s.", table.concat(BLENDS, ", ")) end
    layer.blendMode = value
  end
  if step.group ~= nil then
    if step.group == "" then
      layer.parent = spr
    else
      local group = find_layer(spr, step.group)
      if not group.isGroup then fail("`%s` is not a group layer.", step.group) end
      layer.parent = group
    end
  end
  if step.above ~= nil or step.below ~= nil then
    local other = find_layer(spr, step.above or step.below)
    layer.parent = other.parent
    local at = other.stackIndex
    if step.above ~= nil then
      layer.stackIndex = (layer.stackIndex < at) and at or at + 1
    else
      layer.stackIndex = (layer.stackIndex < at) and at - 1 or at
    end
  elseif step.order == "top" then
    layer.stackIndex = #layer.parent.layers
  elseif step.order == "bottom" then
    layer.stackIndex = 1
  end
  if drawable(layer) then ctx.layer = layer end
  ctx.changed = true
end

function S.remove_layer(ctx, step)
  flush(ctx)
  local layer = find_layer(ctx.spr, step.name)
  if ctx.layer == layer then ctx.layer = nil end
  ctx.spr:deleteLayer(layer)
  ctx.layer = nil
  ctx.changed = true
end

-- Frames were put in at `at`: the frames a step drew on earlier have moved up.
local function shift_touched(ctx, at, count)
  local moved = {}
  for frame in pairs(ctx.touched) do
    moved[frame >= at and frame + count or frame] = true
  end
  ctx.touched = moved
end

-- Frames added: empty at the end or at `at`, or copies of one frame placed after it.
function S.frame(ctx, step)
  flush(ctx)
  local spr = ctx.spr
  local count = step.count or 1
  if step.copy ~= nil then
    if step.copy < 1 or step.copy > #spr.frames then
      fail("`frame` copies frame %d, but the sprite has %d frames.", step.copy, #spr.frames)
    end
    for i = 1, count do spr:newFrame(step.copy + i - 1) end
    shift_touched(ctx, step.copy + 1, count)
    ctx.frame = step.copy + count
    note(ctx, "Frame%s %s %s a copy of frame %d; the frames after moved up.",
      count == 1 and "" or "s",
      count == 1 and tostring(ctx.frame) or (step.copy + 1 .. "-" .. ctx.frame),
      count == 1 and "is" or "are", step.copy)
  else
    local at = step.at or (#spr.frames + 1)
    if at < 1 or at > #spr.frames + 1 then
      fail("`frame` at %d: the sprite has %d frames, so `at` is 1 to %d.", at, #spr.frames, #spr.frames + 1)
    end
    for i = 1, count do spr:newEmptyFrame(at + i - 1) end
    shift_touched(ctx, at, count)
    ctx.frame = at + count - 1
  end
  -- The steps after it draw on the new frame, whatever list the last one named.
  ctx.frames = nil
  for frame = ctx.frame - count + 1, ctx.frame do ctx.touched[frame] = true end
  ctx.changed = true
end

function S.remove_frame(ctx, step)
  flush(ctx)
  local spr = ctx.spr
  local frames = frames_of(ctx, step)
  table.sort(frames, function(a, b) return a > b end)
  if #frames >= #spr.frames then fail("a sprite keeps at least one frame; this would remove all %d.", #spr.frames) end
  local removed, before = {}, 0
  for _, frame in ipairs(frames) do
    removed[frame] = true
    if frame < ctx.frame then before = before + 1 end
    spr:deleteFrame(frame)
  end
  -- The frames the steps were on that are left, each as many places earlier as frames
  -- were removed before it.
  local left = {}
  for _, on in ipairs(ctx.frames or {}) do
    if not removed[on] then
      local earlier = 0
      for _, frame in ipairs(frames) do
        if frame < on then earlier = earlier + 1 end
      end
      left[#left + 1] = on - earlier
    end
  end
  if #left > 0 then
    ctx.frames, ctx.frame = left, left[#left]
  else
    -- The frame the steps were on is now `before` places earlier.
    ctx.frames, ctx.frame = nil, math.max(1, math.min(ctx.frame - before, #spr.frames))
  end
  ctx.touched = {}
  ctx.changed = true
end

function S.duration(ctx, step)
  for _, frame in ipairs(frames_of(ctx, { frame = step.frame or "all" })) do
    ctx.spr.frames[frame].duration = step.ms / 1000
  end
  ctx.changed = true
end

local function find_named(list, name)
  for _, item in ipairs(list) do
    if item.name == name then return item end
  end
  return nil
end

function S.tag(ctx, step)
  local spr = ctx.spr
  local count = #spr.frames
  local tag = find_named(spr.tags, step.name)
  local from = step.from or (tag and tag.fromFrame.frameNumber) or 1
  local to = step.to or (tag and tag.toFrame.frameNumber) or count
  if from < 1 or to > count or from > to then
    fail("the tag `%s` spans frames %d to %d, but the sprite has frames 1 to %d.", step.name, from, to, count)
  end
  if tag == nil then
    tag = spr:newTag(from, to)
    tag.name = step.name
  else
    tag.fromFrame = spr.frames[from]
    tag.toFrame = spr.frames[to]
  end
  if step.direction ~= nil then
    local value = DIRECTIONS[step.direction]
    if value == nil then fail("a tag's `direction` is forward, reverse, pingpong or pingpong_reverse.") end
    tag.aniDir = value
  end
  if step.repeats ~= nil then tag.repeats = step.repeats end
  if step.color ~= nil then tag.color = color_object(ctx, step.color) end
  ctx.changed = true
end

function S.remove_tag(ctx, step)
  local tag = find_named(ctx.spr.tags, step.name)
  if tag == nil then fail("there is no tag `%s`.", step.name) end
  ctx.spr:deleteTag(tag)
  ctx.changed = true
end

function S.slice(ctx, step)
  local spr = ctx.spr
  local slice = find_named(spr.slices, step.name)
  if slice == nil then
    if step.w == nil then fail("a new slice needs `x`, `y`, `w` and `h`.") end
    slice = spr:newSlice(Rectangle(step.x, step.y, step.w, step.h))
    slice.name = step.name
  elseif step.w ~= nil then
    slice.bounds = Rectangle(step.x, step.y, step.w, step.h)
  end
  if step.center ~= nil then slice.center = rect_of(step.center, "a slice's `center`") end
  if step.pivot ~= nil then slice.pivot = Point(step.pivot[1], step.pivot[2]) end
  if step.color ~= nil then slice.color = color_object(ctx, step.color) end
  ctx.changed = true
end

function S.remove_slice(ctx, step)
  local slice = find_named(ctx.spr.slices, step.name)
  if slice == nil then fail("there is no slice `%s`.", step.name) end
  ctx.spr:deleteSlice(slice)
  ctx.changed = true
end

-- The palette or the colour mode may have changed under the symbols.
local function refreshed(ctx)
  ctx.symbols = nil
  ctx.mode = mode_name(ctx.spr.colorMode)
  ctx.changed = true
end

-- Every frame changed: the canvas, the size or the mode.
local function resized(ctx)
  refreshed(ctx)
  ctx.touched = {}
  ctx.all = true
end

-- Where the canvas op puts a width x height canvas on a w x h one: the new canvas's top
-- left in the old canvas's coordinates, and its size.
local function anchored(w, h, step)
  local width, height = step.width or w, step.height or h
  local anchor = step.anchor or "center"
  local x, y = (w - width) // 2, (h - height) // 2
  if anchor:find("left") then x = 0 elseif anchor:find("right") then x = w - width end
  if anchor:find("top") then y = 0 elseif anchor:find("bottom") then y = h - height end
  return x, y, width, height
end

-- The canvas made larger or smaller around what is drawn; nothing is scaled.
function S.canvas(ctx, step)
  flush(ctx)
  local spr = ctx.spr
  spr:crop(anchored(spr.width, spr.height, step))
  resized(ctx)
end

function S.crop(ctx, step)
  flush(ctx)
  local x, y, width, height = need_box(step, "crop")
  ctx.spr:crop(x, y, width, height)
  resized(ctx)
end

-- Every pixel made larger or smaller, with hard edges.
function S.scale(ctx, step)
  flush(ctx)
  local spr = ctx.spr
  local width, height = step.width, step.height
  if step.factor ~= nil then
    width, height = math.floor(spr.width * step.factor + 0.5), math.floor(spr.height * step.factor + 0.5)
  end
  if not width or not height or width < 1 or height < 1 then
    fail("`scale` needs `factor`, or `width` and `height`.")
  end
  spr:resize(width, height)
  resized(ctx)
end

-- A menu command of the program, by its name, on a layer and frame.
function S.command(ctx, step)
  flush(ctx)
  local spr = ctx.spr
  local name = COMMANDS[tostring(step.name):lower()]
  if name == nil then
    fail(
      "the `command` op does not run `%s`: it runs the commands that change the sprite and "
        .. "nothing else (help with the query `commands` lists them). Any other command runs "
        .. "in a script: `app.command.%s{ ui = false, ... }` with action script.",
      tostring(step.name), tostring(step.name)
    )
  end
  local known, command = pcall(function() return app.command[name] end)
  if not known then
    fail("this Aseprite has no command `%s`.", name)
  end
  local layer = step.layer and find_layer(spr, step.layer) or ctx.layer
  local frames = frames_of(ctx, step)
  local count = #spr.frames
  local params = { ui = false }
  for key, value in pairs(step.params or {}) do
    local lowered = tostring(key):lower()
    if lowered:find("file") or lowered:find("folder") or lowered:find("clipboard") or lowered:find("path") then
      fail("the command `%s` takes no `%s` here: a command run as an op reads and writes no file.", name, tostring(key))
    end
    if type(value) == "table" and value.rgba then value = color_object(ctx, value) end
    -- `ui` stays false whatever the job says: a dialog would hold the person's window.
    if lowered ~= "ui" then params[key] = value end
  end
  local once = WHOLE[name] or ((name == "Flip" or name == "Rotate") and params.target ~= "mask")
  if name == "NewFrame" or name == "RemoveFrame" then
    -- A run changes the frames after the one it is on: it puts a frame in after it, copies
    -- its cel into the next, or takes it out and the ones after move down. Run from the
    -- last named to the first, each run finds its frame as the step named it.
    table.sort(frames, function(a, b) return a > b end)
    if name == "RemoveFrame" and #frames >= count then
      fail("a sprite keeps at least one frame; this would remove all %d.", count)
    end
  end
  for i, frame in ipairs(frames) do
    if i == 1 or not once then
      app.sprite = spr
      if layer then app.layer = layer end
      app.frame = frame
      if command(params) == false then
        fail("the command `%s` did not run with those parameters. See help with the query `commands %s`.", name, name)
      end
    end
    ctx.touched[math.min(frame, #spr.frames)] = true
  end
  ctx.frame = math.min(ctx.frame, #spr.frames)
  -- A command that added or removed frames: the list the steps were on is not theirs now.
  if #spr.frames ~= count then ctx.frames = nil end
  ctx.layer = nil
  refreshed(ctx)
end

function S.color_mode(ctx, step)
  flush(ctx)
  local format = step.mode == "gray" and "gray" or step.mode
  mode_value(step.mode)
  app.sprite = ctx.spr
  if app.command.ChangePixelFormat{ ui = false, format = format, dithering = step.dithering or "none" } == false then
    fail("the colour mode could not be changed to `%s`.", tostring(step.mode))
  end
  resized(ctx)
end

local function set_palette(spr, colors)
  local palette = Palette(#colors)
  for i, c in ipairs(colors) do
    palette:setColor(i - 1, Color{ r = c[1], g = c[2], b = c[3], a = c[4] })
  end
  spr:setPalette(palette)
end

function S.palette(ctx, step)
  flush(ctx)
  local spr = ctx.spr
  if step.load ~= nil then spr:loadPalette(step.load) end
  if step.colors ~= nil then
    if #step.colors < 1 or #step.colors > 256 then fail("a palette has 1 to 256 colours.") end
    set_palette(spr, step.colors)
  end
  if step.add ~= nil then
    local palette = spr.palettes[1]
    local size = #palette
    if size + #step.add > 256 then fail("a palette has at most 256 colours; this one has %d.", size) end
    palette:resize(size + #step.add)
    for i, c in ipairs(step.add) do
      palette:setColor(size + i - 1, Color{ r = c[1], g = c[2], b = c[3], a = c[4] })
    end
  end
  ctx.symbols = nil
  ctx.changed = true
end

D.steps = S

-- -------------------------------------------------------------------------------- report

local function blend_name(value)
  for _, name in ipairs(BLENDS) do
    if BlendMode[name:upper()] == value then return name end
  end
  return "normal"
end

local function direction_name(value)
  for name, v in pairs(DIRECTIONS) do
    if v == value then return name end
  end
  return "forward"
end

-- What the sprite is: size, frames, layers top first, tags, slices, palette.
local function describe(spr)
  local frames, layers, tags, slices, palette = array(), array(), array(), array(), array()
  for i, frame in ipairs(spr.frames) do frames[i] = math.floor(frame.duration * 1000 + 0.5) end
  for _, entry in ipairs(layer_list(spr)) do
    local layer = entry.layer
    local cels = array()
    if not layer.isGroup then
      for _, cel in ipairs(layer.cels) do cels[#cels + 1] = cel.frameNumber end
    end
    layers[#layers + 1] = {
      name = layer.name, path = entry.path, depth = entry.depth, kind = kind_of(layer),
      visible = layer.isVisible, opacity = layer.opacity or 255,
      blend = layer.isGroup and "normal" or blend_name(layer.blendMode),
      background = layer.isBackground, cels = cels,
    }
  end
  for _, tag in ipairs(spr.tags) do
    tags[#tags + 1] = {
      name = tag.name, from = tag.fromFrame.frameNumber, to = tag.toFrame.frameNumber,
      direction = direction_name(tag.aniDir), repeats = tag.repeats,
    }
  end
  for _, slice in ipairs(spr.slices) do
    local b = slice.bounds
    local item = { name = slice.name, x = b.x, y = b.y, w = b.width, h = b.height }
    if slice.center then
      item.center = array({ slice.center.x, slice.center.y, slice.center.width, slice.center.height })
    end
    if slice.pivot then item.pivot = array({ slice.pivot.x, slice.pivot.y }) end
    slices[#slices + 1] = item
  end
  local colors = spr.palettes[1]
  for i = 0, math.min(#colors, 256) - 1 do
    local c = colors:getColor(i)
    palette[#palette + 1] = array({ c.red, c.green, c.blue, c.alpha })
  end
  return {
    width = spr.width, height = spr.height, mode = mode_name(spr.colorMode),
    transparent = spr.transparentColor, frames = frames, layers = layers, tags = tags,
    slices = slices, palette = palette, tilesets = #spr.tilesets,
  }
end

D.describe = describe

-- The pixels the report carries: whole frames as they look, or one layer's cels, each in
-- the sprite's own pixel format. `chunks` collects the bytes; an entry says where.
-- `want.bytes`, set only in the window, is the most bytes they may take: one message
-- from the window carries them (`live.PIXEL_BYTES`). A run on a file has no such limit.
-- Returns how many frames were past `want.max`, and the frames that were past
-- `want.bytes` (their numbers, size and that limit), or nil. Neither is sent.
local function pixels(spr, want, touched, chunks, images)
  local frames = want.frames
  if frames == "touched" then
    frames = array()
    for frame = 1, #spr.frames do
      if touched[frame] then frames[#frames + 1] = frame end
    end
    if #frames == 0 then frames[1] = math.min(want.fallback or 1, #spr.frames) end
  elseif frames == "all" then
    frames = array()
    for frame = 1, #spr.frames do frames[#frames + 1] = frame end
  end
  local layer = want.layer and find_layer(spr, want.layer) or nil
  if layer and layer.isGroup then fail("`%s` is a group; name one of its layers.", want.layer) end
  local region = want.region and rect_of(want.region, "`region`") or nil
  if region then
    local r = region:intersect(Rectangle(0, 0, spr.width, spr.height))
    if r.width < 1 or r.height < 1 then
      fail("`region` [%d, %d, %d, %d] is outside the %dx%d canvas.",
        region.x, region.y, region.width, region.height, spr.width, spr.height)
    end
    region = r
  end
  local offset = 0
  for _, chunk in ipairs(chunks) do offset = offset + #chunk end
  local left = want.max or 8
  local skipped, large = 0, array()
  -- Every frame sent has this size, so the limit cuts the list at one place.
  local wide, high = spr.width, spr.height
  if region then wide, high = region.width, region.height end
  local size = wide * high * (PIXEL_SIZE[spr.colorMode] or 4)
  local room = want.bytes
  for _, frame in ipairs(frames or {}) do
    if frame < 1 or frame > #spr.frames then
      fail("frame %s does not exist: the sprite has %d.", tostring(frame), #spr.frames)
    end
    if left <= 0 then
      skipped = skipped + 1
    elseif room and size > room then
      large[#large + 1] = frame
    else
      left = left - 1
      if room then room = room - size end
      local image = Image(spr.spec)
      image:clear()
      if layer then
        local cel = layer:cel(frame)
        if cel and drawable(layer) then image:drawImage(cel.image, cel.position) end
      else
        image:drawSprite(spr, frame)
      end
      local x, y = 0, 0
      if region then
        image = Image(image, region)
        x, y = region.x, region.y
      end
      local bytes = image.bytes
      images[#images + 1] = {
        frame = frame, layer = want.layer, x = x, y = y, w = image.width, h = image.height,
        offset = offset, length = #bytes,
      }
      chunks[#chunks + 1] = bytes
      offset = offset + #bytes
    end
  end
  if #large == 0 then return skipped, nil end
  return skipped, { frames = large, width = wide, height = high, bytes = want.bytes }
end

-- ---------------------------------------------------------------------- the model's Lua

-- With no sandbox around the program, what a script could delete, move, run or send
-- with is taken away first, with `os.getenv`, and what writes a file is held to the
-- call's own folder. Reads are not held: the script still reads any file the person's
-- account can read. Best effort: the boundary is the sandbox, where there is one.
-- Never called in the person's window, whose Lua state other scripts share.
local function harden(stage)
  -- What the checks below call is taken now, before the script runs: the script shares
  -- `string`, `table`, the globals, the strings' metatable and `app` with this code and
  -- can replace what is in them. A string is never given to `tostring` or `%s`, which
  -- would call a `__tostring` the script put on the strings' metatable.
  local error, next, tostring, type = error, next, tostring, type
  local concat, find, gmatch, lower, sub =
    table.concat, string.find, string.gmatch, string.lower, string.sub
  local fs = app.fs
  local normalize, separator = fs.normalizePath, fs.pathSeparator
  local function text(value)
    if type(value) == "string" then return value end
    return tostring(value)
  end
  local root = normalize(stage)
  local function inside(path)
    local full = normalize(text(path))
    return full == root or sub(full, 1, #root + 1) == root .. separator
  end
  local function refuse(path)
    error("a script writes files under OUT only, not " .. text(path), 3)
  end
  -- Every way the API saves a file: the classes' own methods, in their metatables.
  local registry = debug.getregistry()
  for _, class in ipairs({ "doc::Sprite", "ImageObj", "PaletteObj" }) do
    local mt = registry[class]
    for _, method in ipairs({ "saveAs", "saveCopyAs" }) do
      local real = mt and rawget(mt, method)
      if real then
        mt[method] = function(self, target, ...)
          -- A table is copied without its metatable, so the name checked is the one
          -- the program saves to.
          if type(target) == "table" then
            local copy = {}
            for key, value in next, target do copy[key] = value end
            target = copy
          end
          local path = type(target) == "table" and target.filename or target
          if not inside(path) then refuse(path) end
          return real(self, target, ...)
        end
      end
    end
  end
  os.execute, os.remove, os.rename, os.getenv, io.popen, io.output = nil, nil, nil, nil, nil, nil
  package.loadlib, package.cpath = nil, ""
  debug, package.loaded.debug = nil, nil
  WebSocket = nil
  -- A cheap guard against the plain ways to `/proc/<pid>/environ` of the core: a path
  -- that reaches /proc, /dev/fd or /dev/std* is not read. The path is read as text,
  -- part by part: made absolute, with `.`, repeated slashes and `..` taken out, and it
  -- is refused once what it has reached is one of these folders. So `/dev/fd/..`, which
  -- is `/proc/self`, counts wherever it comes in the path. Lua here cannot follow a
  -- link, so a path through any other one still gets there, like
  -- `/var/run/../proc/<pid>/environ` or any link to `/`.
  local roots = { "/proc", "/dev/fd", "/dev/stdin", "/dev/stdout", "/dev/stderr" }
  local function process_path(path)
    path = text(path)
    if sub(path, 1, 1) ~= "/" then path = (fs.currentPath or "") .. "/" .. path end
    local reached = {}
    for part in gmatch(path, "[^/]+") do
      if part == ".." then
        reached[#reached] = nil
      elseif part ~= "." then
        reached[#reached + 1] = part
        if #reached <= 2 then -- each folder is two parts at most
          local spelled = "/" .. concat(reached, "/")
          for j = 1, #roots do
            if spelled == roots[j] then return true end
          end
        end
      end
    end
    return false
  end
  local function unreadable(path)
    return "a script does not read the process folders, not " .. text(path)
  end
  local open = io_open
  io.open = function(path, mode)
    mode = mode or "r"
    if find(mode, "[wa+]") and not inside(path) then
      return nil, "a script writes files under OUT only, not " .. text(path)
    end
    if process_path(path) then return nil, unreadable(path) end
    return open(path, mode)
  end
  local real_lines, real_input = io.lines, io.input
  io.lines = function(path, ...)
    if path ~= nil and process_path(path) then error(unreadable(path), 2) end
    return real_lines(path, ...)
  end
  io.input = function(file)
    if type(file) == "string" and process_path(file) then error(unreadable(file), 2) end
    return real_input(file)
  end
  -- Text only: a precompiled chunk is not checked by the loader. Every way a script loads
  -- code goes through here: `load`, `loadfile`, `dofile`, and `require`, whose own
  -- searchers take a precompiled file and hand a library to the system's loader, and a
  -- script can write either under OUT.
  local real_load, searchpath = load, package.searchpath
  local plain_loadfile = loadfile
  local function real_loadfile(path, ...)
    if path ~= nil and process_path(path) then return nil, unreadable(path) end
    return plain_loadfile(path, ...)
  end
  load = function(chunk, name, _, ...)
    return real_load(chunk, name, "t", ...)
  end
  loadfile = function(path, _, ...)
    return real_loadfile(path, "t", ...)
  end
  dofile = function(path)
    local chunk, problem = real_loadfile(path, "t")
    if not chunk then error(problem, 2) end
    return chunk()
  end
  package.searchers = {
    package.searchers[1],
    function(name)
      local file, tried = searchpath(name, package.path)
      if not file then return tried end
      local chunk, problem = real_loadfile(file, "t")
      if not chunk then
        error("error loading module '" .. name .. "' from file '" .. file .. "':\n\t" .. problem, 0)
      end
      return chunk, file
    end,
  }
  local commands = app.command
  app.command = setmetatable({}, {
    __index = function(_, name)
      if FILE_COMMANDS[lower(text(name))] then
        error("the command `" .. text(name) .. "` writes or runs files and is not run from a script here", 2)
      end
      return commands[name]
    end,
  })
  app.fs = setmetatable({}, {
    __index = function(_, key)
      if key == "removeDirectory" then return nil end
      return fs[key]
    end,
  })
end

local function run_script(ctx, script)
  local prints = {}
  local env = setmetatable({
    sprite = ctx.spr, OUT = script.out, PROJECT = script.project,
    print = function(...)
      local parts = {}
      for i = 1, select("#", ...) do parts[i] = tostring((select(i, ...))) end
      prints[#prints + 1] = table.concat(parts, "\t")
    end,
  }, { __index = _G, __newindex = function(t, key, value) rawset(t, key, value) end })
  local chunk, problem = load(script.code, "=script", "t", env)
  if not chunk then
    fail("the Lua does not parse: %s", tostring(problem))
  end
  if ctx.spr then app.sprite = ctx.spr end
  local ok, err = xpcall(chunk, function(e)
    if type(e) == "table" and e.cogito then return e end
    return debug and debug.traceback(tostring(e), 2) or tostring(e)
  end)
  ctx.prints = table.concat(prints, "\n")
  if not ok then
    if type(err) == "table" and err.cogito then error(err, 0) end
    local text = tostring(err):gsub("\n%s*%[C%]: in function 'xpcall'.*", "")
    error({ cogito = "the Lua failed: " .. text, prints = ctx.prints }, 0)
  end
  local chosen = rawget(env, "sprite")
  if chosen ~= nil and chosen ~= ctx.spr then
    local valid = pcall(function() return chosen.width end)
    if not valid then fail("`sprite` was set to something that is not a sprite.") end
    ctx.spr = chosen
    ctx.mode = mode_name(chosen.colorMode)
  end
  ctx.all = true
  ctx.changed = true
end

-- Every class the program's API has, read from its own Lua registry: methods are plain
-- fields of a class's metatable, properties are in `__getters` and `__setters`.
local function introspect()
  local registry = debug.getregistry()
  local classes = {}
  for name, mt in pairs(registry) do
    if type(name) == "string" and type(mt) == "table" and rawget(mt, "__name") then
      local properties, methods = array(), array()
      for key in pairs(rawget(mt, "__getters") or {}) do
        local setters = rawget(mt, "__setters")
        properties[#properties + 1] = key .. ((setters and setters[key]) and "" or " (read only)")
      end
      for key, value in pairs(mt) do
        if type(value) == "function" and key:sub(1, 2) ~= "__" then methods[#methods + 1] = key end
      end
      table.sort(properties)
      table.sort(methods)
      classes[name] = { properties = properties, methods = methods }
    end
  end
  local globals, enums = array(), {}
  for name, value in pairs(_G) do
    if type(value) == "table" and name:match("^%u") then
      local keys = array()
      local plain = true
      for key, item in pairs(value) do
        if type(key) ~= "string" or type(item) ~= "number" then plain = false break end
        keys[#keys + 1] = key
      end
      if plain and #keys > 0 then
        table.sort(keys)
        enums[name] = keys
      else
        globals[#globals + 1] = name
      end
    elseif name:match("^%u") then
      globals[#globals + 1] = name
    end
  end
  table.sort(globals)
  local app_members = array()
  for key in pairs(app) do app_members[#app_members + 1] = key end
  local mt = getmetatable(app)
  for key in pairs((mt and rawget(mt, "__getters")) or {}) do app_members[#app_members + 1] = key end
  for key, value in pairs(mt or {}) do
    if type(value) == "function" and key:sub(1, 2) ~= "__" then app_members[#app_members + 1] = key .. "()" end
  end
  table.sort(app_members)
  return { classes = classes, enums = enums, globals = globals, app = app_members,
           version = tostring(app.version), api = app.apiVersion }
end

-- -------------------------------------------------------------------------------- limits

-- One cel as the limits count it: its box { x1, y1, x2, y2 } in canvas coordinates, its
-- frame, and its layer's place in layer_list.
local function cel_box(c, x1, y1, x2, y2)
  return { x1, y1, x2, y2, frame = c.frame, layer = c.layer }
end

local function shifted(cels, dx, dy)
  local out = {}
  for i, c in ipairs(cels) do out[i] = cel_box(c, c[1] + dx, c[2] + dy, c[3] + dx, c[4] + dy) end
  return out
end

-- The cels on a w1 x h1 canvas resized to w2 x h2, as a resize moves and scales each
-- one, rounded out.
local function scaled(cels, w1, h1, w2, h2)
  local out = {}
  for i, c in ipairs(cels) do
    out[i] = cel_box(c, c[1] * w2 // w1, c[2] * h2 // h1, -(-c[3] * w2 // w1), -(-c[4] * h2 // h1))
  end
  return out
end

-- What one cel adds to the budget past a w x h canvas: the box of the cel and the canvas
-- together, less the canvas, which is counted for every layer on every frame.
local function past(c, w, h)
  return (math.max(c[3], w) - math.min(c[1], 0)) * (math.max(c[4], h) - math.min(c[2], 0)) - w * h
end

-- The sprite's size as the limits count it: canvas, frames, layers that hold cels, and
-- `cels`, each cel of a layer that is not the background (a background cel is the
-- canvas). A cel keeps what it has outside the canvas, a resize scales that part too,
-- and a step that draws on the cel works on it and the canvas together. `work`, the
-- images steps draw on until `flush`, count as the cels they will be written to: `flush`
-- writes a drawn image back cut to what is drawn on it (shrinkBounds), or no cel.
local function measure(spr, work)
  local layers, cels, at = 0, {}, {}
  for index, entry in ipairs(layer_list(spr)) do
    local layer = entry.layer
    if not layer.isGroup then
      layers = layers + 1
      if not layer.isBackground then
        for _, cel in ipairs(layer.cels) do
          local b, frame = cel.bounds, cel.frameNumber
          cels[#cels + 1] = { b.x, b.y, b.x + b.width, b.y + b.height, frame = frame, layer = index }
          at[index .. ":" .. frame] = #cels
        end
      end
    end
  end
  local gone = {}
  for key, w in pairs(work or {}) do
    if w.dirty and not w.layer.isBackground then
      local layer = tonumber(key:match("^%d+"))
      if w.x == 0 and w.y == 0 and w.image.width == spr.width and w.image.height == spr.height then
        -- A canvas-sized copy is written inside the canvas: it adds nothing past it and
        -- comes near no place or side limit, so it is not scanned (shrinkBounds reads
        -- every pixel, and this runs after every step).
        cels[at[key] or #cels + 1] = { 0, 0, spr.width, spr.height, frame = w.frame, layer = layer }
      else
        -- Kept until a step draws on the copy again (`touch`).
        w.box = w.box or w.image:shrinkBounds()
        local r = w.box
        if r.width == 0 or r.height == 0 then
          if at[key] then gone[at[key]] = true end
        else
          cels[at[key] or #cels + 1] = {
            w.x + r.x, w.y + r.y, w.x + r.x + r.width, w.y + r.y + r.height,
            frame = w.frame, layer = layer,
          }
        end
      end
    end
  end
  if next(gone) then
    local kept = {}
    for index, c in ipairs(cels) do
      if not gone[index] then kept[#kept + 1] = c end
    end
    cels = kept
  end
  return {
    width = spr.width, height = spr.height, frames = #spr.frames, layers = math.max(layers, 1),
    cels = cels,
  }
end

-- The cel pixels the budget counts: the canvas for every layer on every frame, and what
-- each cel that reaches past it adds.
local function cel_pixels(size)
  local total = size.width * size.height * size.frames * size.layers
  for _, c in ipairs(size.cels) do total = total + past(c, size.width, size.height) end
  return total
end

-- Of the cels, the lowest left and top, the highest left and top, and the largest width
-- and height: what a file holds to CEL_PLACE and CEL_SIDE.
local function extent(size)
  local e = { 0, 0, 0, 0, 0, 0 }
  for _, c in ipairs(size.cels) do
    e[1], e[2] = math.min(e[1], c[1]), math.min(e[2], c[2])
    e[3], e[4] = math.max(e[3], c[1]), math.max(e[4], c[2])
    e[5], e[6] = math.max(e[5], c[3] - c[1]), math.max(e[6], c[4] - c[2])
  end
  return e
end

-- A new list of the same cels (each is never changed once made).
local function listed(cels)
  local out = {}
  for i, c in ipairs(cels) do out[i] = c end
  return out
end

-- Copies of the cels on frame `from`, put on frame `to`, added to `out`.
local function copied(cels, out, from, to)
  for _, c in ipairs(cels) do
    if c.frame == from then
      local copy = cel_box(c, c[1], c[2], c[3], c[4])
      copy.frame = to
      out[#out + 1] = copy
    end
  end
end

-- Of `cels`, the key (`frame` or `layer`) whose cels add most past a w x h canvas.
local function most(cels, key, w, h)
  local sums, best, top = {}, nil, -1
  for _, c in ipairs(cels) do
    local k = c[key]
    sums[k] = (sums[k] or 0) + past(c, w, h)
    if sums[k] > top then best, top = k, sums[k] end
  end
  return best
end

-- The layers a copy of the layer at `index` of `all` (layer_list) holds, by their place
-- in it, and how many are not groups: a group's copy holds every layer inside it.
local function inside(all, index)
  local set, count = { [index] = true }, all[index].layer.isGroup and 0 or 1
  for i = index + 1, #all do
    if all[i].depth <= all[index].depth then break end
    set[i] = true
    if not all[i].layer.isGroup then count = count + 1 end
  end
  return set, count
end

-- A command's parameters as Aseprite reads them from Lua (new_params.cpp). One is set
-- when its key is there, whatever the value. An int goes through lua_tointeger, which in
-- Aseprite's Lua floors a float and gives 0 for what is no number, then a C int; a double
-- through lua_tonumber, 0 for what is no number; a bool is Lua's truth, so "false" and 0
-- are true.
local function c_wrap(n)
  return ((n + 0x80000000) & 0xffffffff) - 0x80000000
end

local function int_param(value)
  return c_wrap(math.tointeger(value) or 0)
end

local function double_param(value)
  if type(value) == "string" then value = tonumber(value) end
  return type(value) == "number" and value or 0
end

-- C's int() of a double: toward zero. Past an int's range C++ leaves it undefined (x86
-- gives the lowest int, ARM the highest); the highest, the larger sprite, is counted.
local function c_int(x)
  if x ~= x then return 0 end
  if x >= 0x80000000 then return 0x7fffffff end
  if x < -0x80000000 then return -0x80000000 end
  return math.tointeger(x < 0 and math.ceil(x) or math.floor(x))
end

-- The size SpriteSize makes of a width x height sprite (cmd_sprite_size.cpp, 1.3.18.6):
-- `scale` sets both sides; else with lockRatio the first of width, height, scaleX and
-- scaleY sets both; else width (or scaleX) sets the width and height (or scaleY) the
-- height. Each side is then held to 1..65535.
local function sprite_size(width, height, p)
  local w, h = width, height
  if p.scale ~= nil then
    local s = double_param(p.scale)
    w, h = c_int(width * s), c_int(height * s)
  elseif p.lockRatio ~= nil and p.lockRatio ~= false then
    local ratio = width / height
    if p.width ~= nil then
      w = int_param(p.width)
      h = c_int(w / ratio)
    elseif p.height ~= nil then
      h = int_param(p.height)
      w = c_int(h * ratio)
    elseif p.scaleX ~= nil or p.scaleY ~= nil then
      local s = p.scaleX
      if s == nil then s = p.scaleY end
      s = double_param(s)
      w, h = c_int(s * width), c_int(s * height)
    end
  else
    if p.width ~= nil then
      w = int_param(p.width)
    elseif p.scaleX ~= nil then
      w = c_int(double_param(p.scaleX) * width)
    end
    if p.height ~= nil then
      h = int_param(p.height)
    elseif p.scaleY ~= nil then
      h = c_int(double_param(p.scaleY) * height)
    end
  end
  return math.max(1, math.min(w, 65535)), math.max(1, math.min(h, 65535))
end

-- The box CanvasSize crops a width x height sprite to, in its coordinates
-- (cmd_canvas_size.cpp): `bounds` when it is there (anything but a table is an empty
-- box), else the canvas grown by left, top, right and bottom; at least 1x1.
local function canvas_size(width, height, p)
  local x, y, w, h = 0, 0, 0, 0
  local b = p.bounds
  if b == nil then
    local left, top = int_param(p.left), int_param(p.top)
    x, y = c_wrap(-left), c_wrap(-top)
    w = c_wrap(width + left + int_param(p.right))
    h = c_wrap(height + top + int_param(p.bottom))
  elseif type(b) == "table" then
    if b.x ~= nil then
      x, y = int_param(b.x), int_param(b.y)
      if b.width ~= nil then w, h = int_param(b.width), int_param(b.height) else w, h = int_param(b.w), int_param(b.h) end
    else
      x, y, w, h = int_param(b[1]), int_param(b[2]), int_param(b[3]), int_param(b[4])
    end
  end
  return x, y, math.max(w, 1), math.max(h, 1)
end

-- What a step makes of that size, as far as is known before it runs. `made` holds the
-- layers earlier steps of the job make. A command's own effect is known only after,
-- except SpriteSize and CanvasSize, whose parameters say the size.
local function grown(spr, size, step, made)
  local out = {
    width = size.width, height = size.height, frames = size.frames, layers = size.layers,
    cels = size.cels,
  }
  local op = step.op
  local command = op == "command" and COMMANDS[tostring(step.name):lower()] or nil
  local params = type(step.params) == "table" and step.params or {}
  if op == "scale" then
    if step.factor ~= nil then
      out.width = math.floor(size.width * step.factor + 0.5)
      out.height = math.floor(size.height * step.factor + 0.5)
    else
      out.width, out.height = step.width or size.width, step.height or size.height
    end
    out.cels = scaled(size.cels, size.width, size.height, out.width, out.height)
  elseif op == "canvas" then
    -- The canvas moves; each cel stays where it is, whole.
    local x, y, w, h = anchored(size.width, size.height, step)
    out.width, out.height, out.cels = w, h, shifted(size.cels, -x, -y)
  elseif op == "crop" then
    out.width, out.height = step.w or size.width, step.h or size.height
    out.cels = shifted(size.cels, -(step.x or 0), -(step.y or 0))
  elseif command == "SpriteSize" then
    out.width, out.height = sprite_size(size.width, size.height, params)
    out.cels = scaled(size.cels, size.width, size.height, out.width, out.height)
  elseif command == "CanvasSize" then
    local x, y, w, h = canvas_size(size.width, size.height, params)
    out.width, out.height, out.cels = w, h, shifted(size.cels, -x, -y)
    local trim = params.trimOutside
    if trim ~= nil and trim ~= false then
      -- What is outside the new canvas is cut off each cel.
      local kept = {}
      for _, c in ipairs(out.cels) do
        local x1, y1, x2, y2 = math.max(c[1], 0), math.max(c[2], 0), math.min(c[3], w), math.min(c[4], h)
        if x1 < x2 and y1 < y2 then kept[#kept + 1] = cel_box(c, x1, y1, x2, y2) end
      end
      out.cels = kept
    end
  elseif command == "NewFrame" then
    -- Each frame the step names gets a copy with its cels right after it, and the frames
    -- after move up. That is NewFrame's default; its other `content` makes no more frames
    -- or cels. With no frame named, the current one is not known before the step runs:
    -- the frame whose cels add most stands for it.
    local named = step.frame
    if named == "all" then
      named = {}
      for f = 1, size.frames do named[f] = f end
    elseif type(named) == "number" then
      named = { named }
    elseif type(named) ~= "table" then
      named = { most(size.cels, "frame", size.width, size.height) or 1 }
    end
    local copy, to, up = {}, {}, 0
    for _, f in ipairs(named) do copy[f] = true end
    for f = 1, size.frames do
      to[f] = f + up
      if copy[f] then up = up + 1 end
    end
    out.frames = size.frames + up
    out.cels = {}
    for _, c in ipairs(size.cels) do
      local moved = cel_box(c, c[1], c[2], c[3], c[4])
      moved.frame = to[c.frame] or c.frame
      out.cels[#out.cels + 1] = moved
      if copy[c.frame] then
        local again = cel_box(c, c[1], c[2], c[3], c[4])
        again.frame = moved.frame + 1
        out.cels[#out.cels + 1] = again
      end
    end
  elseif command == "DuplicateLayer" then
    -- A copy of the layer with its cels, and of a group, of every layer inside it: the
    -- layer the step names, or else the layer or group whose copy adds most.
    local all, sums = layer_list(spr), {}
    for _, c in ipairs(size.cels) do sums[c.layer] = (sums[c.layer] or 0) + past(c, size.width, size.height) end
    local named = step.layer and find_layer(spr, step.layer, true)
    local copy, layers, top = {}, 1, -1
    local function weigh(set, count)
      local cost = count * size.width * size.height * size.frames
      for k in pairs(set) do cost = cost + (sums[k] or 0) end
      if cost > top then copy, layers, top = set, count, cost end
    end
    for index, entry in ipairs(all) do
      if named == nil or entry.layer == named then weigh(inside(all, index)) end
    end
    if named == nil then
      -- Copies earlier steps of the job made are counted under layers of their own.
      for k in pairs(sums) do
        if k < 0 then weigh({ [k] = true }, 1) end
      end
    end
    out.layers = size.layers + layers
    out.cels = listed(size.cels)
    local ids, last = {}, size.layers
    for _, c in ipairs(size.cels) do
      if copy[c.layer] then
        if ids[c.layer] == nil then
          last = last + 1
          ids[c.layer] = -last
        end
        local again = cel_box(c, c[1], c[2], c[3], c[4])
        again.layer = ids[c.layer]
        out.cels[#out.cels + 1] = again
      end
    end
  elseif op == "frame" then
    -- The frames put in move the ones after them up; a copy holds the cels of its frame.
    local count, from = step.count or 1, step.copy
    local at = from and from + 1 or step.at or size.frames + 1
    out.frames = size.frames + count
    out.cels = {}
    for _, c in ipairs(size.cels) do
      local moved = cel_box(c, c[1], c[2], c[3], c[4])
      if c.frame >= at then moved.frame = c.frame + count end
      out.cels[#out.cels + 1] = moved
    end
    if from then
      for i = 1, count do copied(size.cels, out.cels, from, from + i) end
    end
  elseif op == "remove_frame" and type(step.frame) == "table" then
    out.frames = math.max(1, size.frames - #step.frame)
    local gone = {}
    for _, f in ipairs(step.frame) do gone[f] = true end
    out.cels = {}
    for _, c in ipairs(size.cels) do
      if not gone[c.frame] then
        local moved = cel_box(c, c[1], c[2], c[3], c[4])
        for f in pairs(gone) do
          if f < c.frame then moved.frame = moved.frame - 1 end
        end
        out.cels[#out.cels + 1] = moved
      end
    end
  elseif op == "remove_layer" then
    out.layers = math.max(1, size.layers - 1)
    local named = find_layer(spr, step.name, true)
    local layer = named and layer_index(spr, named)
    out.cels = {}
    for _, c in ipairs(size.cels) do
      if c.layer ~= layer then out.cels[#out.cels + 1] = c end
    end
  elseif op == "cel" or op == "layer" then
    local name = op == "cel" and step.layer or step.name
    if op == "cel" then out.frames = math.max(size.frames, step.frame or 1) end
    if op == "layer" and step.rename ~= nil then made[step.rename] = true end
    if name ~= nil and step.kind ~= "group" and not made[name] and find_layer(spr, name, true) == nil then
      made[name] = true
      out.layers = size.layers + 1
    end
  end
  return out
end

-- Refuse a size past the limits, where a step makes it larger than it was: the canvas's
-- side, the budget (cel_pixels), and where a file can keep a cel. `began`, the budget the
-- file held when the job began, is never refused for a step to come back to.
local function within(before, after, began)
  if (after.width > MAX_SIDE and after.width > before.width)
      or (after.height > MAX_SIDE and after.height > before.height) then
    fail("this would make the canvas %dx%d, and a side is at most %d.", after.width, after.height, MAX_SIDE)
  end
  local total = cel_pixels(after)
  if total > MAX_CEL_PIXELS and total > math.max(cel_pixels(before), began or 0) then
    local frames = ("%d frame%s and %d layer%s"):format(after.frames, after.frames == 1 and "" or "s",
      after.layers, after.layers == 1 and "" or "s")
    local plain = after.width * after.height * after.frames * after.layers
    if total == plain then
      fail(
        "this would make the sprite %dx%d with %s: %d cel pixels (width x height x frames x "
          .. "layers), and a sprite holds at most %d. Use a smaller canvas, or fewer frames or layers.",
        after.width, after.height, frames, total, MAX_CEL_PIXELS
      )
    end
    fail(
      "this would make the sprite %dx%d with %s: %d cel pixels (width x height x frames x "
        .. "layers, and %d more where cels reach past the canvas), and a sprite holds at most %d. "
        .. "Use a smaller canvas, or fewer frames or layers. " .. TRIM,
      after.width, after.height, frames, total, total - plain, MAX_CEL_PIXELS
    )
  end
  local was = extent(before)
  for _, c in ipairs(after.cels) do
    local w, h = c[3] - c[1], c[4] - c[2]
    if (c[1] < -CEL_PLACE and c[1] < was[1]) or (c[2] < -CEL_PLACE and c[2] < was[2])
        or (c[1] >= CEL_PLACE and c[1] > was[3]) or (c[2] >= CEL_PLACE and c[2] > was[4])
        or (w > CEL_SIDE and w > was[5]) or (h > CEL_SIDE and h > was[6]) then
      fail("this would put a %dx%d cel at (%d, %d), and a file keeps a cel whose left and top "
        .. "are %d to %d and whose sides are at most %d: a cel keeps what it has outside the "
        .. "%dx%d canvas. " .. TRIM, w, h, c[1], c[2], -CEL_PLACE, CEL_PLACE - 1, CEL_SIDE,
        after.width, after.height)
    end
  end
end

-- Whether a job's steps keep the sprite within the limits, as far as is known before any
-- runs: the window asks before it opens a transaction. Nil when they do, or the report of
-- the step that would not.
function D.preflight(job, spr)
  local at = 0
  local ok, problem = pcall(function()
    local size, made = measure(spr), {}
    for index, step in ipairs(job.steps or {}) do
      at = index
      local after = grown(spr, size, step, made)
      within(size, after)
      size = after
    end
  end)
  if ok or type(problem) ~= "table" or not problem.cogito then return nil end
  return { ok = false, error = problem.cogito, step = at, notes = array(), images = array() }
end

-- ----------------------------------------------------------------------------- the job

local function open_sprite(job)
  local source = job.sprite or {}
  if source.new then
    local new = source.new
    local spr = Sprite(new.width, new.height, mode_value(new.mode or "rgb"))
    if new.palette then
      local colors = new.palette
      if new.mode == "indexed" and colors[1] and colors[1][4] ~= 0 and #colors < 256 then
        -- Entry 0 is an indexed sprite's transparent colour: kept for that.
        local shifted = { { 0, 0, 0, 0 } }
        for _, c in ipairs(colors) do shifted[#shifted + 1] = c end
        colors = shifted
      end
      set_palette(spr, colors)
    end
    if new.palette_file then spr:loadPalette(new.palette_file) end
    if new.layer then spr.layers[1].name = new.layer end
    return spr
  end
  if source.open then
    local spr = Sprite{ fromFile = source.open }
    if spr == nil then fail("Aseprite could not open %s.", source.shown or source.open) end
    return spr
  end
  return nil
end

-- Run one job. Returns the report and the pixel bytes its `images` point into. With
-- `live`, a sprite open in the window, the job's steps run on it and nothing is opened
-- or saved here: the extension does that, inside a transaction.
function D.run(job, live)
  local chunks = {}
  local ctx = {
    work = {}, order = {}, held = 0, touched = {}, notes = array(), frame = 1, step = 0, changed = false,
  }
  local function body()
    local report = { ok = true, notes = ctx.notes, images = array() }
    if live and (job.script or job.introspect) then
      -- The window is the person's program, with whatever trust they gave it.
      fail("a script runs on the file, never in the window.")
    end
    if job.introspect then report.api = introspect() end
    ctx.spr = live or open_sprite(job)
    if ctx.spr then ctx.mode = mode_name(ctx.spr.colorMode) end
    if job.sprite and job.sprite.new then ctx.changed = true end
    local size, began
    for index, step in ipairs(job.steps or {}) do
      ctx.step = index
      local run = S[step.op]
      if run == nil then fail("there is no op `%s`.", tostring(step.op)) end
      if ctx.spr == nil then fail("there is no sprite to change.") end
      -- Held to the limits before it runs, as far as its size is known then, and after,
      -- where a command's is.
      size = size or measure(ctx.spr, ctx.work)
      -- What the file held when the job began: a job may bring art past the canvas in and
      -- take it out again, and is held only where it ends past both.
      began = began or cel_pixels(size)
      within(size, grown(ctx.spr, size, step, {}), began)
      run(ctx, step)
      local after = measure(ctx.spr, ctx.work)
      within(size, after, began)
      size = after
    end
    ctx.step = 0
    if ctx.spr then flush(ctx) end
    if job.script then
      if job.script.harden then harden(job.script.stage or job.script.out) end
      run_script(ctx, job.script)
      report.prints = ctx.prints
    end
    local spr = ctx.spr
    if spr then
      report.sprite = describe(spr)
      report.changed = ctx.changed
      local touched = array()
      for frame = 1, #spr.frames do
        if ctx.touched[frame] then touched[#touched + 1] = frame end
      end
      report.touched = touched
      if job.report then
        local want = job.report
        if ctx.all and want.frames == "touched" then
          want = setmetatable({ frames = "all" }, { __index = want })
        end
        report.skipped, report.left_out = pixels(spr, want, ctx.touched, chunks, report.images)
      end
      if job.save and not live then
        spr:saveAs(job.save)
      end
    end
    return report
  end
  local ok, report = xpcall(body, function(e)
    if type(e) == "table" and e.cogito then
      return { ok = false, error = e.cogito, step = ctx.step, prints = e.prints or ctx.prints }
    end
    local trace = debug and debug.traceback(tostring(e), 2) or tostring(e)
    return { ok = false, error = "the driver failed: " .. trace, step = ctx.step, internal = true }
  end)
  return report, chunks
end

-- Batch mode: the job is a file, and so are the report and the pixels.
function D.batch(job_path)
  local file = assert(io_open(job_path, "rb"))
  local job = json_decode(file:read("a"))
  file:close()
  local report, chunks = D.run(job)
  if job.pixels and #chunks > 0 then
    local blob = assert(io_open(job.pixels, "wb"))
    for _, chunk in ipairs(chunks) do blob:write(chunk) end
    blob:close()
  end
  local out = assert(io_open(job.result, "wb"))
  out:write(json_encode(report))
  out:close()
end

if app.params and app.params.cogito_job then
  D.batch(app.params.cogito_job)
end

return D
