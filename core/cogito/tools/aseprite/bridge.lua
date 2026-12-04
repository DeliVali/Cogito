-- The bridge, appended to the driver in Cogito's extension (`live.bridge_source` puts
-- `D`, `TOKEN`, `PORTS` and `VERSION` before it). It dials out to the core on loopback,
-- one socket to each port a core may listen on, and answers the core's requests about
-- the sprites open in this window.
--
-- It runs the driver's steps and nothing else. The files it reads by a path the core
-- sends are a sprite it opens (`open`, `reload`) and a palette a `palette` step names;
-- the one file it writes is an open sprite's own, saved as File > Save does. No Lua the
-- core sends is run.
--
-- The port is fixed, so whatever answers there must first prove it holds the token
-- Cogito wrote into this file, and this side proves the same back; the token itself is
-- never sent. Until then no request is answered.

local sockets = {}

-- The most bytes of pixels an answer carries when the core does not ask for them in a
-- binary message: as hex inside the report they take twice that, 32 MiB, under the
-- 64 MiB a core before extension 5 reads in one message.
local PIXEL_BYTES = 16 * 1024 * 1024

local K = {
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
}

-- SHA-256 (FIPS 180-4) of a string, as hex. Lua has none, and the proof needs one.
local function sha256(message)
  local function rotate(x, n) return ((x >> n) | (x << (32 - n))) & 0xffffffff end
  local h = {
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  }
  local bits = #message * 8
  message = message .. "\128" .. string.rep("\0", (55 - #message) % 64) .. string.pack(">I8", bits)
  for at = 1, #message, 64 do
    local w = { string.unpack(">I4I4I4I4I4I4I4I4I4I4I4I4I4I4I4I4", message, at) }
    for i = 17, 64 do
      local x, y = w[i - 15], w[i - 2]
      local s0 = rotate(x, 7) ~ rotate(x, 18) ~ (x >> 3)
      local s1 = rotate(y, 17) ~ rotate(y, 19) ~ (y >> 10)
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) & 0xffffffff
    end
    local a, b, c, d, e, f, g, last = table.unpack(h)
    for i = 1, 64 do
      local s1 = rotate(e, 6) ~ rotate(e, 11) ~ rotate(e, 25)
      local choose = (e & f) ~ (~e & g)
      local t1 = (last + s1 + choose + K[i] + w[i]) & 0xffffffff
      local s0 = rotate(a, 2) ~ rotate(a, 13) ~ rotate(a, 22)
      local majority = (a & b) ~ (a & c) ~ (b & c)
      last, g, f, e = g, f, e, (d + t1) & 0xffffffff
      d, c, b, a = c, b, a, (t1 + s0 + majority) & 0xffffffff
    end
    local now = { a, b, c, d, e, f, g, last }
    for i = 1, 8 do h[i] = (h[i] + now[i]) & 0xffffffff end
  end
  return string.format(string.rep("%08x", 8), table.unpack(h))
end

-- What one side sends to show it holds the token (`live.proof`).
local function proof(nonce, who)
  return sha256(TOKEN .. ":" .. nonce .. ":" .. who)
end

local function fresh_nonce()
  local parts = { tostring(os.time()), tostring(os.clock()) }
  for i = 1, 8 do parts[#parts + 1] = tostring(math.random(0, 0x7fffffff)) end
  return sha256(table.concat(parts, "-")):sub(1, 32)
end

local function hex(bytes)
  local out = {}
  for at = 1, #bytes, 256 do
    local last = math.min(at + 255, #bytes)
    out[#out + 1] = string.format(string.rep("%02x", last - at + 1), bytes:byte(at, last))
  end
  return table.concat(out)
end

local function same(a, b)
  return a ~= "" and b ~= "" and app.fs.normalizePath(a) == app.fs.normalizePath(b)
end

-- The open sprite that is this file, if any.
local function find(path)
  for _, spr in ipairs(app.sprites) do
    if same(spr.filename, path) then return spr end
  end
  return nil
end

-- Save the sprite to its own file, as the person's Ctrl+S does: the File > Save command
-- on it. (`sprite:saveAs` is for a script writing a file of its choosing, and Aseprite
-- asks the person about each such file.)
local function save(spr)
  local before = app.sprite
  app.sprite = spr
  app.command.SaveFile()
  if before and before ~= spr then app.sprite = before end
  return not spr.isModified
end

local handle = {}

-- What is open here.
function handle.list()
  local open = D.array()
  for _, spr in ipairs(app.sprites) do
    open[#open + 1] = {
      file = spr.filename, modified = spr.isModified, width = spr.width, height = spr.height,
    }
  end
  return { sprites = open }
end

-- A job's steps on the open sprite, as one undoable action. A step that fails undoes
-- the ones before it. With `save` the sprite is saved after a change, so the file is
-- what the window shows. A job that would pass the driver's limits is refused before
-- anything runs. Returns the report and the pixel bytes its `images` point into: at
-- most `pixel_bytes` of them, what the core says one binary message from here may carry.
function handle.job(message)
  local spr = find(message.file)
  if spr == nil then return { open = false } end
  if type(message.job.report) == "table" then
    local most = message.binary == true and message.pixel_bytes or nil
    message.job.report.bytes = math.type(most) == "integer" and most > 0 and most or PIXEL_BYTES
  end
  local report, chunks
  local done, problem = true, nil
  local steps = message.job.steps
  local refused = steps ~= nil and #steps > 0 and D.preflight(message.job, spr) or nil
  if steps == nil or #steps == 0 then
    -- A read: no transaction, which would mark the sprite as changed.
    report, chunks = D.run(message.job, spr)
  elseif refused then
    report = refused
  else
    done, problem = pcall(function()
      app.transaction("Cogito", function()
        report, chunks = D.run(message.job, spr)
        if not report.ok then error("undone", 0) end
      end)
    end)
  end
  if report == nil then
    return { open = true, ok = false, error = "the window failed: " .. tostring(problem) }
  end
  report.open = true
  if report.ok and report.changed and message.save then save(spr) end
  report.modified = spr.isModified
  app.refresh()
  return report, chunks
end

-- Show a file here: the tab that has it, or a new one.
function handle.open(message)
  local spr = find(message.file)
  if spr == nil then
    app.command.OpenFile{ filename = message.file }
    spr = find(message.file)
  end
  if spr then app.sprite = spr end
  return { open = spr ~= nil }
end

-- Save what the person changed, before the core works on the file.
function handle.save(message)
  local spr = find(message.file)
  if spr == nil then return { open = false } end
  local was = spr.isModified
  if was then save(spr) end
  return { open = true, saved = was, modified = spr.isModified }
end

-- The file changed on disk: show it. Not while the person has unsaved work in it.
function handle.reload(message)
  local spr = find(message.file)
  if spr == nil then return { open = false } end
  if spr.isModified then return { open = true, reloaded = false } end
  spr:close()
  app.command.OpenFile{ filename = message.file }
  local again = find(message.file)
  if again then app.sprite = again end
  return { open = again ~= nil, reloaded = again ~= nil }
end

-- Answer one request from the core on `ws`. One the core has stopped waiting for is not
-- started (`live.Bridge` says why): its `deadline` is past (a second of os.time), or the
-- core cancelled it.
local function answer(ws, message)
  local reply, pixels
  local run = handle[message.kind]
  if message.cancelled then
    reply = { ok = false, ran = false, error = "the core cancelled it before it started" }
  elseif type(message.deadline) == "number" and os.time() >= message.deadline then
    reply = { ok = false, ran = false, error = "the core stopped waiting before it started" }
  elseif run == nil then
    reply = { ok = false, error = "the window does not know that request" }
  else
    local fine, result, chunks = pcall(run, message)
    reply = fine and result or { ok = false, error = "the window failed: " .. tostring(result) }
    if fine then pixels = chunks end
  end
  reply.id = message.id
  -- A core that asks for it (`binary`) gets the pixels next, as they are, in one binary
  -- message, and the report says how many bytes it has. One that does not, a core before
  -- extension 5, reads them as hex inside the report.
  local binary = message.binary == true and pixels ~= nil and #pixels > 0
  if binary then
    local size = 0
    for _, chunk in ipairs(pixels) do size = size + #chunk end
    reply.pixels = size
  elseif pixels and #pixels > 0 then
    reply.pixels = hex(table.concat(pixels))
  end
  ws:sendText(D.json_encode(reply))
  if binary then ws:sendBinary(table.unpack(pixels)) end
end

-- Which window keeps the core is the core's rule (`live.Bridge` says it). This side's
-- part: Aseprite's WebSocket always dials again by itself, and its API has no option to
-- turn that off. It dials at once when the line breaks, then between minreconnectwait and
-- maxreconnectwait seconds apart while the core cannot be reached, so a core that
-- restarts finds this window again. Only close() stops it, and this side closes when the
-- core says another window took its place.
--
-- Requests are answered in the order they came, one on each tick of a timer and not as
-- they arrive: Aseprite runs every socket message waiting for it before it ticks a timer
-- (src/ui/manager.cpp; tried in 1.3.18.6), so a `cancel` sent while this window was busy
-- is read before the request it names starts. Where Aseprite has no Timer they are
-- answered as they arrive.
local function serve(port)
  local ws, timer
  local nonce, trusted, replaced = nil, false, false
  local queue, busy = {}, false
  local function next_request()
    timer:stop()
    if busy or #queue == 0 then return end
    busy = true
    local fine, problem = pcall(answer, ws, table.remove(queue, 1))
    busy = false
    if #queue > 0 then timer:start() end
    if not fine then error(problem, 0) end
  end
  if Timer then timer = Timer{ interval = 0.001, ontick = next_request } end
  ws = WebSocket{
    url = string.format("ws://127.0.0.1:%d/cogito", port),
    deflate = false,
    minreconnectwait = 1,
    maxreconnectwait = 5,
    onreceive = function(kind, data)
      -- What was already on its way when this window was replaced (the line breaking, a
      -- connection opened again) is let be.
      if replaced then return end
      if kind == WebSocketMessageType.OPEN then
        -- What came on a line that broke is not answered: the core gave up on it.
        nonce, trusted, queue = fresh_nonce(), false, {}
        ws:sendText(D.json_encode({
          hello = true, nonce = nonce, version = VERSION, aseprite = tostring(app.version),
          api = app.apiVersion,
        }))
      elseif kind == WebSocketMessageType.CLOSE then
        trusted, queue = false, {}
      elseif kind == WebSocketMessageType.TEXT then
        local parsed, message = pcall(D.json_decode, data)
        if not parsed or type(message) ~= "table" then return end
        if not trusted then
          -- Whoever answers on the port must show it holds the token first.
          if nonce and message.proof == proof(nonce, "core") and type(message.nonce) == "string" then
            trusted = true
            ws:sendText(D.json_encode({ proof = proof(message.nonce, "window") }))
          end
          return
        end
        if message.kind == "replaced" then
          -- Another window took the core: stop dialling, or the two would take it from
          -- each other for ever. init dials again when Aseprite starts or reloads this.
          replaced, queue = true, {}
          ws:close()
          return
        end
        if message.kind == "cancel" then
          -- Not answered: it is no request.
          for _, waiting in ipairs(queue) do
            if waiting.id == message.request then waiting.cancelled = true end
          end
          return
        end
        if not timer then return answer(ws, message) end
        queue[#queue + 1] = message
        -- A dialog that a request opens reads the socket while the request runs: what
        -- comes then waits until it is done.
        if not busy and not timer.isRunning then timer:start() end
      end
    end,
  }
  ws:connect()
  return ws
end

function init(plugin)
  for _, port in ipairs(PORTS) do sockets[#sockets + 1] = serve(port) end
end

function exit(plugin)
  for _, ws in ipairs(sockets) do ws:close() end
  sockets = {}
end
