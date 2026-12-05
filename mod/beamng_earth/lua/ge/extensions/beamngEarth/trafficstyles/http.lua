-- Traffic Driver Styles: a small HTTP/1.0 client on LuaSocket's TCP that never blocks the game: the request is sent
-- and the answer read a little each frame (step). Plain HTTP only (the game's Lua has no TLS). Only the host name's
-- lookup (DNS) can wait, once per request.
local H = {}

H.TIMEOUT_S = 40
H.MAX_BYTES = 4 * 1024 * 1024

local function urlencode(s)
  return (tostring(s):gsub('[^%w%-_%.~]', function(c) return string.format('%%%02X', c:byte()) end))
end
H.urlencode = urlencode

-- Pure: the request's bytes.
function H.requestBytes(method, host, path, body, ua)
  body = body or ''
  return table.concat({
    string.format('%s %s HTTP/1.0', method, path),
    'Host: ' .. host,
    'User-Agent: ' .. (ua or 'TrafficDriverStyles/1.0 (BeamNG mod)'),
    'Accept: */*',
    'Content-Type: application/x-www-form-urlencoded',
    'Content-Length: ' .. #body,
    'Connection: close',
    '', body }, '\r\n')
end

local function dechunk(s)
  local out, i = {}, 1
  while true do
    local a, b, size = s:find('^(%x+)[^\r\n]*\r\n', i)
    if not a then break end
    local n = tonumber(size, 16)
    if not n or n == 0 then break end
    out[#out + 1] = s:sub(b + 1, b + n)
    i = b + n + 3
  end
  return table.concat(out)
end

-- Pure: an answer's bytes -> status (number), body | nil, why
function H.parse(raw)
  if type(raw) ~= 'string' then return nil, 'nothing' end
  local head, body = raw:match('^(.-)\r\n\r\n(.*)$')
  if not head then return nil, 'no headers' end
  local status = tonumber(head:match('^HTTP/%d%.%d (%d%d%d)'))
  if not status then return nil, 'bad status line' end
  if head:lower():find('transfer%-encoding:%s*chunked') then body = dechunk(body) end
  return status, body
end

-- Starts a request. socketLib: LuaSocket (require('socket')); clock: the current time (s). -> handle | nil, why
function H.start(socketLib, host, port, method, path, body, clock)
  if not (socketLib and socketLib.tcp) then return nil, 'no LuaSocket' end
  local s = socketLib.tcp()
  if not s then return nil, 'no TCP socket' end
  s:settimeout(0)
  local ok, err = s:connect(host, port or 80)
  if not ok and err ~= 'timeout' and err ~= 'Operation already in progress' then
    pcall(s.close, s)
    return nil, 'connect: ' .. tostring(err)
  end
  return { sock = s, lib = socketLib, out = H.requestBytes(method, host, path, body), sent = 0, parts = {}, bytes = 0,
           started = clock or 0, state = 'connecting' }
end

-- One step (each frame). -> 'pending' | 'done', status, body | 'error', why
function H.step(h, clock)
  if not h or not h.sock then return 'error', 'no request' end
  if (clock or 0) - h.started > H.TIMEOUT_S then H.close(h) return 'error', 'timeout' end
  local s = h.sock
  if h.state == 'connecting' then
    local _, w = h.lib.select({}, { s }, 0)
    if not (w and w[1]) then return 'pending' end
    h.state = 'sending'
  end
  if h.state == 'sending' then
    local last, err, partial = s:send(h.out, h.sent + 1)
    if last then h.sent = last elseif partial and partial > 0 then h.sent = partial end
    if err and err ~= 'timeout' then H.close(h) return 'error', 'send: ' .. tostring(err) end
    if h.sent >= #h.out then h.state = 'receiving' end
    return 'pending'
  end
  -- receiving: whatever has come, until the server closes
  for _ = 1, 64 do
    local data, err, partial = s:receive(8192)
    local got = data or partial
    if got and #got > 0 then
      h.parts[#h.parts + 1] = got
      h.bytes = h.bytes + #got
      if h.bytes > H.MAX_BYTES then H.close(h) return 'error', 'too big' end
    end
    if err == 'closed' then
      H.close(h)
      local status, body = H.parse(table.concat(h.parts))
      if not status then return 'error', body end
      return 'done', status, body
    elseif err == 'timeout' then
      return 'pending'
    elseif err then
      H.close(h)
      return 'error', 'receive: ' .. tostring(err)
    end
  end
  return 'pending'
end

function H.close(h)
  if h and h.sock then pcall(h.sock.close, h.sock) h.sock = nil end
end

return H
