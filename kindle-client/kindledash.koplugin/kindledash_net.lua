--[[
HTTP that never blocks the UI.

Every request is a coroutine that yields whenever its socket has nothing to do, and UIManager
resumes it a moment later. A computer that is asleep or unreachable therefore costs nothing:
taps, menus and page turns keep working.
]]
local UIManager = require("ui/uimanager")
local logger = require("logger")
local socket = require("socket")
local socket_url = require("socket.url")

local Net = {}

local FAST, SLOW = 0.03, 1 -- seconds between looks at a busy / an idle socket

local Request = {}
Request.__index = Request

local function now()
    return socket.gettime()
end

function Request:cancel()
    self.dead = true
    UIManager:unschedule(self.step)
    if self.sock then
        pcall(self.sock.close, self.sock)
        self.sock = nil
    end
end

-- Runs inside the coroutine: give the UI a turn, then check the deadline.
function Request:pause(idle)
    if now() > self.deadline then
        error({ message = "timed out" }, 0)
    end
    coroutine.yield(idle and SLOW or FAST)
end

function Request:connect(host, port)
    local sock = socket.tcp()
    self.sock = sock
    sock:settimeout(0)
    local ok, err = sock:connect(host, port)
    if ok or err == "already connected" then return end
    if err ~= "timeout" and err ~= "Operation already in progress" then
        error({ message = err }, 0)
    end
    local connect_by = now() + 5
    while true do
        local _, writable = socket.select(nil, { sock }, 0)
        if writable and writable[1] then
            -- Writable also means "refused"; asking for the peer tells them apart.
            if sock:getpeername() then return end
            local _, why = sock:connect(host, port)
            if why == "already connected" then return end
            error({ message = why or "connection refused" }, 0)
        end
        if now() > connect_by then
            error({ message = "no answer" }, 0)
        end
        self:pause()
    end
end

-- Does the certificate name this host? Handles "*.example.org" for one level, as browsers do.
local function certificate_names(cert, host)
    host = host:lower()
    local parent = host:match("^[^.]+(%..+)$")
    for oid, names in pairs(cert and cert:extensions() or {}) do
        if oid == "2.5.29.17" then -- subjectAltName
            for _, name in ipairs(names.dNSName or {}) do
                name = name:lower()
                if name == host or name:sub(1, 2) == "*." and name:sub(2) == parent then return true end
            end
        end
    end
    return false
end

-- KOReader starts in its own folder, where it keeps the list of trusted certificate authorities.
local CA_FILE = "data/ca-bundle.crt"

function Request:secure(host)
    local ssl = require("ssl")
    local wrapped, err = ssl.wrap(self.sock, { mode = "client", protocol = "any", options = { "all", "no_sslv2", "no_sslv3" }, verify = "peer", cafile = CA_FILE })
    if not wrapped then error({ message = err }, 0) end
    self.sock = wrapped
    wrapped:settimeout(0)
    pcall(wrapped.sni, wrapped, host)
    while true do
        local ok, why = wrapped:dohandshake()
        if ok then
            if not certificate_names(wrapped:getpeercertificate(), host) then
                error({ message = "the certificate belongs to another site" }, 0)
            end
            return
        end
        if why ~= "wantread" and why ~= "wantwrite" and why ~= "timeout" then
            error({ message = why }, 0)
        end
        self:pause()
    end
end

function Request:send(data)
    local pos = 1
    while pos <= #data do
        local sent, err, last = self.sock:send(data, pos)
        pos = (sent or last or pos - 1) + 1
        if not sent and err ~= "timeout" and err ~= "wantwrite" and err ~= "wantread" then
            error({ message = err }, 0)
        end
        if pos <= #data then self:pause() end
    end
end

function Request:receive()
    local chunks, size, head, need = {}, 0, nil, nil
    while true do
        local data, err, partial = self.sock:receive(32768)
        local got = data or partial
        if got and #got > 0 then
            chunks[#chunks + 1] = got
            size = size + #got
            if size > 16 * 1024 * 1024 then error({ message = "answer too large" }, 0) end
        end
        if not head and size > 0 then
            local all = table.concat(chunks)
            chunks = { all }
            local _, stop = all:find("\r\n\r\n", 1, true)
            if stop then
                head = all:sub(1, stop)
                chunks = { all:sub(stop + 1) }
                size = size - stop
                need = tonumber(head:lower():match("\r\ncontent%-length:%s*(%d+)"))
            end
        end
        if head and need and size >= need then break end
        if not data then
            if err == "closed" then
                if not head or need and size < need then error({ message = "connection lost" }, 0) end
                break
            elseif err ~= "timeout" and err ~= "wantread" and err ~= "wantwrite" then
                error({ message = err }, 0)
            end
            self:pause(self.idle and not head)
        else
            coroutine.yield(0) -- a full buffer: let input through, then keep reading
        end
    end
    local headers = {}
    for key, value in head:gmatch("\r\n([^:\r\n]+):[ \t]*([^\r\n]*)") do
        headers[key:lower()] = value
    end
    return tonumber(head:match("^HTTP/%d%.%d (%d+)")), headers, table.concat(chunks)
end

--[[
Net.request{ url=, method=, body=, headers=, timeout=, idle=, callback=function(code, headers, body, err) }
`idle` marks a long poll: its socket is checked once a second instead of 30 times.
Returns an object with :cancel(). The callback never runs after cancel, and runs exactly once otherwise.
]]
function Net.request(args)
    local self = setmetatable({ deadline = now() + (args.timeout or 20), idle = args.idle }, Request)
    local parts = socket_url.parse(args.url) or {}
    local tls = parts.scheme == "https"
    local port = tonumber(parts.port) or (tls and 443 or 80)

    local run = coroutine.create(function()
        if not parts.host then error({ message = "bad address" }, 0) end
        self:connect(parts.host, port)
        if tls then self:secure(parts.host) end
        local body = args.body or ""
        local target = (parts.path or "/") .. (parts.query and "?" .. parts.query or "")
        local lines = {
            (args.method or "GET") .. " " .. target .. " HTTP/1.0",
            "Host: " .. parts.host .. (parts.port and ":" .. parts.port or ""),
            "Connection: close",
            "User-Agent: KindleDash",
            "Content-Length: " .. #body,
        }
        if #body > 0 then lines[#lines + 1] = "Content-Type: application/json" end
        for key, value in pairs(args.headers or {}) do lines[#lines + 1] = key .. ": " .. value end
        self:send(table.concat(lines, "\r\n") .. "\r\n\r\n" .. body)
        return self:receive()
    end)

    self.step = function()
        if self.dead then return end
        local ok, a, headers, body = coroutine.resume(run)
        if self.dead then return end
        if ok and coroutine.status(run) ~= "dead" then
            UIManager:scheduleIn(a, self.step)
            return
        end
        self:cancel()
        if ok then
            args.callback(a, headers, body)
        else
            local message = type(a) == "table" and a.message or tostring(a)
            logger.dbg("KindleDash: request failed:", args.url, message)
            args.callback(nil, {}, "", message)
        end
    end
    UIManager:nextTick(self.step)
    return self
end

-- This device's own address, found without sending anything.
function Net.localAddress()
    local udp = socket.udp()
    if not udp then return nil end
    udp:setpeername("192.0.2.1", 9)
    local ip = udp:getsockname()
    udp:close()
    if ip and ip:match("^%d+%.%d+%.%d+%.%d+$") and ip ~= "0.0.0.0" and not ip:match("^127%.") then
        return ip
    end
end

--[[
Look for a Kindle Dash server on the local /24 network.
`want_id` limits the match to the computer used before. callback(url or nil, server_id)
]]
function Net.discover(port, want_id, callback)
    local own = Net.localAddress()
    if not own then
        UIManager:nextTick(function() callback(nil) end)
        return { cancel = function() end }
    end
    local prefix, last = own:match("^(.*%.)(%d+)$")
    local search = { probes = {}, open = {}, next_host = 1 }
    local finished = false

    local function close_all()
        for _, p in pairs(search.probes) do pcall(p.sock.close, p.sock) end
        search.probes = {}
    end
    local function finish(url, id)
        if finished then return end
        finished = true
        close_all()
        UIManager:unschedule(search.step)
        if search.request then search.request:cancel() end
        callback(url, id)
    end
    function search:cancel()
        finished = true
        close_all()
        UIManager:unschedule(self.step)
        if self.request then self.request:cancel() end
    end
    local function ask_next()
        local host = table.remove(search.open, 1)
        if not host then return end
        local url = ("http://%s:%d"):format(host, port)
        search.request = Net.request{ url = url .. "/api/health", timeout = 4, callback = function(code, _, body)
            search.request = nil
            local id = code == 200 and body:find('"app": "kindle-dash"', 1, true) and body:match('"id": "([%w]+)"')
            if id and (not want_id or want_id == "" or id == want_id) then
                finish(url, id)
            end
        end }
    end
    search.step = function()
        if finished then return end
        while #search.probes < 24 and search.next_host < 255 do
            local host = prefix .. search.next_host
            if tostring(search.next_host) ~= last then
                local sock = socket.tcp()
                if not sock then break end
                sock:settimeout(0)
                sock:connect(host, port)
                table.insert(search.probes, { sock = sock, host = host, by = now() + 1.2 })
            end
            search.next_host = search.next_host + 1
        end
        local list = {}
        for _, p in ipairs(search.probes) do list[#list + 1] = p.sock end
        local ready = {}
        if #list > 0 then
            local _, writable = socket.select(nil, list, 0)
            for _, s in ipairs(writable or {}) do ready[s] = true end
        end
        for i = #search.probes, 1, -1 do
            local p = search.probes[i]
            if ready[p.sock] or now() > p.by then
                if ready[p.sock] and p.sock:getpeername() then table.insert(search.open, p.host) end
                pcall(p.sock.close, p.sock)
                table.remove(search.probes, i)
            end
        end
        if not search.request then ask_next() end
        if #search.probes == 0 and search.next_host >= 255 and not search.request and #search.open == 0 then
            finish(nil)
            return
        end
        UIManager:scheduleIn(0.1, search.step)
    end
    UIManager:nextTick(search.step)
    return search
end

return Net
