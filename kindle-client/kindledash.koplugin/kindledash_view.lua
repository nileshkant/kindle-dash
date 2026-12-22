--[[
The full-screen dashboard.

The server decides what to show; this widget fetches frames, refreshes only the pixels that changed,
passes taps back, and copes with Wi-Fi drops, sleep and a computer that is switched off.
]]
local Blitbuffer = require("ffi/blitbuffer")
local ButtonDialog = require("ui/widget/buttondialog")
local DataStorage = require("datastorage")
local Device = require("device")
local Geom = require("ui/geometry")
local GestureRange = require("ui/gesturerange")
local InfoMessage = require("ui/widget/infomessage")
local InputContainer = require("ui/widget/container/inputcontainer")
local NetworkMgr = require("ui/network/manager")
local PluginShare = require("pluginshare")
local QRMessage = require("ui/widget/qrmessage")
local RenderImage = require("ui/renderimage")
local UIManager = require("ui/uimanager")
local logger = require("logger")
local _ = require("gettext")
local Net = require("kindledash_net")
local Screen = Device.screen

local CACHE_DIR = DataStorage:getDataDir() .. "/cache"
local LAST_FRAME = CACHE_DIR .. "/kindledash.png"
local RETRY = { 3, 5, 10, 20, 40, 60 }
local LOW_BATTERY = 12
local AWAKE_AGAIN = 300 -- seconds

local SCREENS = {
    { "dashboard", _("Dashboard") }, { "clock", _("Clock") }, { "weather", _("Weather") },
    { "agenda", _("Agenda") }, { "todos", _("To-do") }, { "habits", _("Habits") },
    { "focus", _("Focus") }, { "stocks", _("Markets") }, { "news", _("News") },
    { "daily", _("Quote") }, { "note", _("Note") }, { "world", _("World") },
    { "photo", _("Photo") },
}

local GESTURES = _([[
Tap the right or left edge
    Next or previous screen
Swipe left or right
    Next or previous screen
Swipe up or down
    Next page, or next photo
Tap a task, habit or button
    Tick it, or press it
Tap a section of the dashboard
    Open its full screen
Tap the top or the middle, or hold
    Menu

A screen you pick by swiping stays for two minutes, then the rotation carries on. A screen picked from the menu stays until you choose Auto-rotate.]])

local View = InputContainer:extend{
    name = "kindledash_view",
    covers_fullscreen = true,
    settings = nil, -- shared with main.lua: get(key), set(key, value)
    local_version = "",
    auto_suspend = nil, -- KOReader's plugin of that name, if it is on
    on_closed = nil,
}

local function urlencode(text)
    return (tostring(text):gsub("[^%w%-_%.~]", function(c) return ("%%%02X"):format(c:byte()) end))
end

function View:init()
    self.alive = true
    self.queue = {}
    self.failures = 0
    self.ghosting = 0
    self.zones = {}
    self.etag = ""
    self.prev_rotation = Screen:getRotationMode()
    self:applyOrientation(self.settings:get("orientation") or "portrait")
    self.tick = function() self:enqueue("tick") end
    self.repaint = function() self:paintPending() end
    if Device:hasKeys() then
        self.key_events = {
            Exit = { { Device.input.group.Back } },
            Forward = { { Device.input.group.PgFwd } },
            Backward = { { Device.input.group.PgBack } },
            Menu = { { "Menu" } },
        }
    end
end

function View:onExit() self:close() return true end
function View:onForward() self:enqueue("next") return true end
function View:onBackward() self:enqueue("prev") return true end
function View:onMenu() self:showMenu() return true end

-- --- lifecycle -----------------------------------------------------------------------

function View:onShow()
    self:keepAwake(true)
    self:loadLastFrame()
    UIManager:setDirty(self, "full")
    if NetworkMgr:isWifiOn() or not Device:hasWifiToggle() then
        self:enqueue("tick")
    else
        NetworkMgr:runWhenConnected(function()
            if self.alive then self:enqueue("tick") end
        end)
        self:scheduleTick(8)
    end
    return true
end

function View:close()
    UIManager:close(self, "full")
end

function View:onCloseWidget()
    if not self.alive then return end
    self.alive = false
    self:stopNetwork()
    UIManager:unschedule(self.repaint)
    self:keepAwake(false)
    self:setLight(true)
    self:saveLastFrame(true)
    if Screen:getRotationMode() ~= self.prev_rotation then
        Screen:setRotationMode(self.prev_rotation)
    end
    if self.frame then
        self.frame:free()
        self.frame = nil
    end
    if self.on_closed then self.on_closed() end
end

function View:stopNetwork()
    UIManager:unschedule(self.tick)
    self.queue = {}
    for _, name in ipairs({ "request", "poll", "search" }) do
        if self[name] then
            self[name]:cancel()
            self[name] = nil
        end
    end
end

function View:onSuspend()
    self.suspended = true
    self:stopNetwork()
end

function View:onResume()
    if not self.suspended then return end
    self.suspended = false
    self.failures = 0
    self.force_full = true
    if self.awake then
        self:blockScreensaver()
    else
        self:keepAwake(true)
    end
    self:scheduleTick(2)
end

function View:onNetworkConnected()
    if self.alive and not self.suspended and self.failures > 0 then
        self.failures = 0
        self:scheduleTick(1)
    end
end

-- Stop the Kindle's own screensaver and KOReader's auto-suspend. Every hold is released exactly once.
function View:keepAwake(on)
    if on and not self.awake then
        self.awake = true
        UIManager:preventStandby()
        self.paused_before = PluginShare.pause_auto_suspend
        PluginShare.pause_auto_suspend = true
        -- KOReader resets the Kindle's sleep timer every few minutes. Doing that while the screensaver is
        -- blocked can crash the Kindle's power service, so tell KOReader to leave the timer alone.
        self.keepalive_before = PluginShare.keepalive
        PluginShare.keepalive = true
        self:blockScreensaver()
    elseif not on and self.awake then
        self.awake = false
        UIManager:allowStandby()
        PluginShare.pause_auto_suspend = self.paused_before
        PluginShare.keepalive = self.keepalive_before
        if Device:isKindle() and not self.keepalive_before then
            os.execute("lipc-set-prop com.lab126.powerd preventScreenSaver 0")
            local timer = self.auto_suspend -- KOReader's own timer stopped meanwhile
            if timer and timer._unschedule_kindle and timer._start_kindle then
                timer:_unschedule_kindle()
                timer:_start_kindle()
            end
        end
    end
end

-- The Kindle forgets this when its power service restarts, so it is repeated now and then.
function View:blockScreensaver()
    self.awake_at = os.time()
    if Device:isKindle() then
        os.execute("lipc-set-prop com.lab126.powerd preventScreenSaver 1")
    end
end

function View:battery()
    local powerd = Device:getPowerDevice()
    local ok, level = pcall(powerd.getCapacity, powerd)
    local ok2, charging = pcall(powerd.isCharging, powerd)
    level = ok and tonumber(level) or 0
    return level > 0 and level or nil, ok2 and charging and true or false
end

-- Brightness in percent, 0 = off. While quiet hours keep the light off, this is the level it returns to.
function View:brightness()
    if not Device:hasFrontlight() then return nil end
    local powerd = Device:getPowerDevice()
    local level = self.light_was_on and powerd.fl_intensity or powerd:frontlightIntensity()
    if level <= powerd.fl_min then return 0 end
    return math.max(1, math.floor(level / powerd.fl_max * 100 + 0.5))
end

function View:setBrightness(percent)
    local powerd = Device:getPowerDevice()
    self.light_was_on = nil
    if percent <= 0 then
        powerd:turnOffFrontlight()
    else
        powerd:setIntensity(math.max(powerd.fl_min + 1, math.floor(percent / 100 * powerd.fl_max + 0.5)))
    end
end

-- The server's instruction is "key=percent", or "back=back" once a scheduled time is over. Each key is
-- obeyed once, so whatever the reader sets by hand stays until the next instruction.
function View:obeyLight(order)
    local key, value = (order or ""):match("^([%w%-]+)=(%w+)$")
    if not key or not Device:hasFrontlight() or key == self.settings:get("light_key") then return end
    local level = tonumber(value)
    if value == "back" then
        level = self.settings:get("light_before")
        self.settings:set("light_before", nil)
    elseif key:match("^on%-") and not self.settings:get("light_before") then
        self.settings:set("light_before", self:brightness())
    end
    self.settings:set("light_key", key)
    if level then
        self:setBrightness(level)
        self.again = true -- tell the server the new level
    end
end

function View:setLight(on, order)
    local powerd = Device:getPowerDevice()
    if not Device:hasFrontlight() then return end
    if on then self:obeyLight(order) end
    if not on and not self.light_was_on and powerd:isFrontlightOn() then
        self.light_was_on = true
        powerd:turnOffFrontlight()
    elseif on and self.light_was_on then
        self.light_was_on = nil
        powerd:turnOnFrontlight()
    end
end

-- --- geometry and painting ---------------------------------------------------------------

function View:applyOrientation(orientation)
    self.orientation = orientation
    local mode = orientation == "landscape" and Screen.DEVICE_ROTATED_CLOCKWISE or Screen.DEVICE_ROTATED_UPRIGHT
    if Screen:getRotationMode() ~= mode then
        Screen:setRotationMode(mode)
    end
    self.dimen = Geom:new{ x = 0, y = 0, w = Screen:getWidth(), h = Screen:getHeight() }
    self.ges_events = {}
    for name, ges in pairs({ Tap = "tap", Swipe = "swipe", Hold = "hold" }) do
        self.ges_events[name] = { GestureRange:new{ ges = ges, range = self.dimen } }
    end
end

function View:paintTo(bb, x, y)
    if self.frame and self.frame:getWidth() == self.dimen.w and self.frame:getHeight() == self.dimen.h then
        bb:blitFrom(self.frame, x, y, 0, 0, self.dimen.w, self.dimen.h)
        if Screen.night_mode then
            bb:invertRect(x, y, self.dimen.w, self.dimen.h) -- the server has its own dark theme
        end
    else
        bb:paintRect(x, y, self.dimen.w, self.dimen.h, Blitbuffer.COLOR_WHITE)
    end
    if self:isOffline() then
        local r = math.floor(self.dimen.w / 120)
        local cx, cy = x + self.dimen.w - 3 * r, y + 3 * r
        bb:paintCircle(cx, cy, r + 3, Blitbuffer.COLOR_WHITE)
        bb:paintCircle(cx, cy, r, Blitbuffer.COLOR_BLACK)
    end
end

function View:isOffline()
    return self.failures >= 2
end

function View:onTop()
    return UIManager:getTopmostVisibleWidget() == self
end

-- Refresh `rects` (nil = everything). While a menu covers the dashboard, remember it for later.
function View:refresh(mode, rects)
    if not self:onTop() then
        self.pending = true
        UIManager:unschedule(self.repaint)
        UIManager:scheduleIn(0.5, self.repaint)
        return
    end
    self.pending = nil
    if rects and mode ~= "full" then
        for _, r in ipairs(rects) do
            UIManager:setDirty(self, mode, Geom:new{ x = r[1], y = r[2], w = r[3], h = r[4] })
        end
    else
        UIManager:setDirty(self, mode, self.dimen)
    end
end

function View:paintPending()
    if not self.alive or not self.pending then return end
    if self:onTop() then
        self:refresh("ui")
    else
        UIManager:scheduleIn(0.5, self.repaint)
    end
end

function View:decode(png)
    if png:sub(1, 4) ~= "\137PNG" then return nil end
    local ok, bb = pcall(RenderImage.renderImageData, RenderImage, png, #png, false, self.dimen.w, self.dimen.h)
    return ok and bb or nil
end

function View:loadLastFrame()
    if self.settings:get("last_orientation") ~= self.orientation then return end
    local f = io.open(LAST_FRAME, "rb")
    if not f then return end
    local png = f:read("*a")
    f:close()
    self.frame = self:decode(png)
end

-- Kept for a cold start without the computer. Written rarely, to spare the flash storage.
function View:saveLastFrame(closing)
    if not self.png or not closing and os.time() - (self.saved_at or 0) < 3600 then return end
    self.saved_at = os.time()
    local f = io.open(LAST_FRAME, "wb")
    if not f then return end
    f:write(self.png)
    f:close()
    self.settings:set("last_orientation", self.orientation)
end

-- --- talking to the server --------------------------------------------------------------------

function View:url(path, params)
    local base = self.settings:get("server_url"):gsub("/+$", "")
    local parts = {}
    for key, value in pairs(params or {}) do
        parts[#parts + 1] = key .. "=" .. urlencode(value)
    end
    return base .. path .. (#parts > 0 and "?" .. table.concat(parts, "&") or "")
end

function View:headers()
    local token = self.settings:get("token")
    return token and token ~= "" and { ["X-Kindle-Token"] = token } or {}
end

function View:scheduleTick(seconds)
    UIManager:unschedule(self.tick)
    if self.alive and not self.suspended then
        UIManager:scheduleIn(seconds, self.tick)
    end
end

-- One request at a time. Background ticks give way to anything the reader does.
function View:enqueue(nav, action, on_done)
    if not self.alive or self.suspended then return end
    if not action and (nav == "tick" or nav == "stay") then
        if self.request or #self.queue > 0 then
            self.again = self.again or nav == "stay"
            return
        end
    elseif #self.queue >= 4 then
        return
    end
    table.insert(self.queue, { nav = nav, action = action, on_done = on_done })
    self:pump()
end

function View:pump()
    if self.request or not self.alive or self.suspended then return end
    local job = table.remove(self.queue, 1)
    if not job then
        if self.again then
            self.again = nil
            self:enqueue("stay")
        end
        return
    end
    UIManager:unschedule(self.tick)
    local level, charging = self:battery()
    if level and level <= LOW_BATTERY and not charging then
        self:keepAwake(false) -- let the device sleep rather than drain it flat
    elseif not self.awake then
        self:keepAwake(true)
    elseif math.abs(os.time() - self.awake_at) >= AWAKE_AGAIN then
        self:blockScreensaver()
    end
    local params = {
        dev = self.settings:get("device_id"), nav = job.nav, orient = self.orientation, have = self.frame and self.etag or "",
        bat = level, chg = charging and 1 or 0, pv = self.local_version, action = job.action, light = self:brightness(),
    }
    local request_headers = self:headers()
    if not request_headers["X-Kindle-Token"] or self.refused then
        request_headers["X-Kindle-Pair"] = "1" -- the server answers with a key if it is private and expects this Kindle
    end
    self.request = Net.request{
        url = self:url(job.action and "/api/touch" or "/frame.png", params),
        method = job.action and "POST" or "GET",
        headers = request_headers,
        callback = function(code, headers, body, err)
            self.request = nil
            if not self.alive then return end
            local ok, problem = pcall(self.receive, self, job, code, headers, body, err)
            if not ok then
                logger.warn("KindleDash: could not show a frame:", problem)
                self:scheduleTick(30)
            end
            self:pump()
        end,
    }
end

function View:receive(job, code, headers, body, err)
    if job.action and (code == 400 or code == 404) then
        self:scheduleTick(1) -- the task was removed meanwhile; fetch a current frame
        self.etag = ""
        return
    end
    if code == 401 or code == 403 then
        if not self.refused then
            UIManager:show(InfoMessage:new{ text = _("Kindle Dash is private and does not know this Kindle yet.\n\nOn your computer, open Kindle Dash, go to the Kindle tab and press “Add a Kindle”.") })
        end
        self.refused = true
    end
    if code ~= 200 and code ~= 204 then
        self:failed(self.refused and _("This Kindle has not been added yet") or err or ("HTTP " .. tostring(code)))
        if self.pressed then
            self:refresh("ui", { self.pressed })
            self.pressed = nil
        end
        return
    end

    local was_offline = self:isOffline()
    self.failures = 0
    self.notified = nil
    self.refused = nil
    self.last_ok = os.time()
    self.link = headers["x-kindle-link"] or ""
    if headers["x-kindle-grant"] then
        self.settings:set("token", headers["x-kindle-grant"])
        self.again = true -- use it at once, which completes the pairing
    end
    self.version = headers["x-kindle-version"] or self.version
    self.screen = headers["x-kindle-screen"]
    self.pin = headers["x-kindle-pin"] or ""
    self.mode = headers["x-kindle-mode"] or ""
    self.theme = headers["x-kindle-theme"] or ""
    self.server_plugin = headers["x-kindle-plugin"] or ""
    if self.server_plugin ~= "" then self.settings:set("server_plugin", self.server_plugin) end

    local turned = headers["x-kindle-orientation"] and headers["x-kindle-orientation"] ~= self.orientation
    if turned then
        self:applyOrientation(headers["x-kindle-orientation"])
        self.settings:set("orientation", self.orientation)
    end

    if code == 200 then
        local bb = self:decode(body)
        if not bb then
            self:failed(_("The picture arrived damaged"))
            return
        end
        if self.frame then self.frame:free() end
        self.frame, self.png, self.etag = bb, body, headers["x-kindle-frame"] or ""
        self:readZones(headers)
        self:show(headers, turned or was_offline)
        self:saveLastFrame()
    else
        self:readZones(headers)
        if self.force_full then
            self.force_full = nil
            self:refresh("full")
        elseif was_offline or self.pressed then
            self:refresh("ui")
        end
    end
    self.pressed = nil
    self:setLight(headers["x-kindle-light"] ~= "off", headers["x-kindle-brightness"])
    self:scheduleTick(tonumber(headers["x-kindle-next"]) or 60)
    if not self.poll then self:listen() end
    if job.on_done then job.on_done() end
end

function View:readZones(headers)
    self.zones = {}
    local sx = self.dimen.w / (self.orientation == "landscape" and 1448 or 1072)
    local sy = self.dimen.h / (self.orientation == "landscape" and 1072 or 1448)
    self.sx, self.sy = sx, sy
    for action, x1, y1, x2, y2 in (headers["x-kindle-touch-map"] or ""):gmatch("([^,;]+),(%d+),(%d+),(%d+),(%d+)") do
        table.insert(self.zones, { action = action, x1 = x1 * sx, y1 = y1 * sy, x2 = x2 * sx, y2 = y2 * sy })
    end
end

-- Choose the gentlest refresh that still leaves a clean screen. `ghosting` counts full-screen
-- equivalents of partial updates; a ticking clock adds little, a new screen adds one.
function View:show(headers, everything)
    local rects, area
    local dirty = headers["x-kindle-dirty"]
    if dirty and not everything and self.sx == 1 and self.sy == 1 then
        rects, area = {}, 0
        for x, y, w, h in dirty:gmatch("(%d+),(%d+),(%d+),(%d+)") do
            table.insert(rects, { tonumber(x), tonumber(y), tonumber(w), tonumber(h) })
            area = area + w * h
        end
        if self.pressed then table.insert(rects, self.pressed) end
        area = area / (self.dimen.w * self.dimen.h)
    end
    self.ghosting = self.ghosting + math.max(area or 1, 0.05)
    local every = tonumber(headers["x-kindle-flash-every"]) or 10
    if self.force_full or headers["x-kindle-flash"] == "1" or self.ghosting >= every then
        self.force_full = nil
        self.ghosting = 0
        self:refresh("full")
    else
        self:refresh("ui", rects)
    end
end

function View:failed(why)
    self.failures = self.failures + 1
    self.problem = why
    logger.info("KindleDash: no frame:", why, "attempt", self.failures)
    if self.failures == 2 then self:refresh("ui") end -- shows the offline dot
    if self.poll then
        self.poll:cancel()
        self.poll = nil
    end
    self:scheduleTick(RETRY[math.min(self.failures, #RETRY)])
    -- The computer may simply have been given a new address by the router.
    if (self.failures == 2 or self.failures % 20 == 0) and not self.search then
        self:findServer()
    end
end

function View:findServer()
    local port = tonumber(self.settings:get("server_url"):match(":(%d+)/*$")) or 8080
    self.search = Net.discover(port, self.settings:get("server_id"), function(url, id)
        self.search = nil
        if not self.alive then return end
        if url then
            logger.info("KindleDash: found the server at", url)
            self.settings:set("server_url", url)
            self.settings:set("server_id", id)
            self:scheduleTick(0.1)
        elseif not self.frame and not self.notified then
            self.notified = true
            UIManager:show(InfoMessage:new{
                text = _("Kindle Dash cannot reach your computer.") .. "\n\n" .. self.settings:get("server_url") .. "\n" .. tostring(self.problem) .. "\n\n"
                    .. _("Check that it is on, that Kindle Dash is running there, and that both use the same Wi-Fi. This screen keeps trying."),
            })
        end
    end)
end

-- The server holds this request open and answers the moment something changes.
function View:listen()
    if not self.alive or self.suspended or self.poll or not self.version then return end
    local level, charging = self:battery()
    self.poll = Net.request{
        url = self:url("/api/poll", { since = self.version, wait = 50, dev = self.settings:get("device_id"), bat = level, chg = charging and 1 or 0, pv = self.local_version }),
        headers = self:headers(),
        timeout = 65,
        idle = true,
        callback = function(code, _headers, body)
            self.poll = nil
            if not self.alive then return end
            local version = code == 200 and body:match("^[%w%.]+$")
            if not version then
                -- The next tick re-opens the poll once a frame has arrived; look soon in case the server restarted.
                if not self.request then self:scheduleTick(3) end
                return
            end
            if version ~= self.version then
                self.version = version
                self:enqueue("stay")
            end
            self:listen()
        end,
    }
end

function View:post(path, json, on_done)
    Net.request{
        url = self:url(path), method = "POST", body = json, headers = self:headers(),
        callback = function(code)
            if self.alive and on_done then on_done(code == 200) end
        end,
    }
end

-- --- touch --------------------------------------------------------------------------------------

function View:zoneAt(x, y)
    -- Later zones are drawn on top of earlier ones, so rows win over the section they sit in.
    for i = #self.zones, 1, -1 do
        local z = self.zones[i]
        if x >= z.x1 and x <= z.x2 and y >= z.y1 and y <= z.y2 then return z end
    end
end

-- E-ink answers slowly, so acknowledge the finger at once by inverting what it touched.
function View:press(z)
    local x, y = math.max(0, math.floor(z.x1)), math.max(0, math.floor(z.y1))
    local w, h = math.min(self.dimen.w - x, math.ceil(z.x2 - z.x1)), math.min(self.dimen.h - y, math.ceil(z.y2 - z.y1))
    self.pressed = { x, y, w, h }
    Screen.bb:invertRect(x, y, w, h)
    UIManager:setDirty(nil, "fast", Geom:new{ x = x, y = y, w = w, h = h })
end

function View:onTap(_, ges)
    if not ges or not ges.pos then return true end
    local x, y, w, h = ges.pos.x, ges.pos.y, self.dimen.w, self.dimen.h
    if self.screen == "sleep" then
        self:enqueue("next") -- the server treats the first touch as "wake up"
        return true
    end
    local zone = self:zoneAt(x, y)
    if zone and not self:isOffline() then
        if zone.action:match("^goto:") then
            self:enqueue(zone.action)
        elseif not self.pressed then
            self:press(zone)
            self:enqueue("stay", zone.action)
        end
    elseif y < h * 0.1 then
        self:showMenu()
    elseif x > w * 0.65 then
        self:enqueue("next")
    elseif x < w * 0.35 then
        self:enqueue("prev")
    else
        self:showMenu()
    end
    return true
end

function View:onSwipe(_, ges)
    local nav = ges and ({ west = "next", east = "prev", north = "down", south = "up" })[ges.direction]
    if nav then
        self:enqueue(nav)
    elseif ges then -- a diagonal swipe cleans the screen, as everywhere in KOReader
        self.ghosting = 0
        UIManager:setDirty(self, "full", self.dimen)
    end
    return true
end

function View:onHold()
    self:showMenu()
    return true
end

-- --- menu ------------------------------------------------------------------------------------------

function View:showMenu()
    if self.dialog then return end
    local dialog
    local function item(text, action, enabled)
        return { text = text, enabled = enabled, callback = function()
            UIManager:close(dialog)
            self.dialog = nil
            action()
        end }
    end
    local function nav(text, target)
        return item(text, function() self:enqueue(target) end)
    end

    local rows = { { nav(_("◀ Previous"), "prev"), item(_("Refresh"), function()
        self.force_full = true
        self.etag = ""
        self:enqueue("stay")
    end), nav(_("Next ▶"), "next") } }
    local row = {}
    for _, s in ipairs(SCREENS) do
        table.insert(row, nav((s[1] == self.screen and "✓ " or "") .. s[2], "pin:" .. s[1]))
        if #row == 4 then
            table.insert(rows, row)
            row = {}
        end
    end
    if #row > 0 then
        local held = self.pin == "auto" or self.pin == "smart" or self.pin == "" and (self.mode == "auto" or self.mode == "smart")
        table.insert(row, nav((held and "✓ " or "") .. _("Auto-rotate"), "auto"))
        table.insert(rows, row)
    end
    local dark = self.theme == "dark"
    table.insert(rows, {
        item((dark and "✓ " or "") .. _("Dark"), function()
            self:post("/api/config", dark and '{"theme":"light"}' or '{"theme":"dark"}', function(ok)
                if ok then self:enqueue("stay") end
            end)
        end),
        nav(self.orientation == "portrait" and _("Turn sideways") or _("Turn upright"), self.orientation == "portrait" and "rotate:landscape" or "rotate:portrait"),
        item(_("Phone link"), function()
            local side = math.floor(math.min(self.dimen.w, self.dimen.h) * 0.7)
            UIManager:show(QRMessage:new{ text = (self.link and self.link ~= "" and self.link .. "/#today") or self:url("/#today"), width = side, height = side })
        end),
        item(_("Gestures"), function() UIManager:show(InfoMessage:new{ text = GESTURES, show_icon = false }) end),
    })
    if self.server_plugin and self.server_plugin ~= "" and self.server_plugin ~= self.local_version and self.update_plugin then
        table.insert(rows, { item(_("Update this plugin to ") .. self.server_plugin, function() self.update_plugin() end) })
    end
    local last = { item(_("Exit to KOReader"), function() self:close() end) }
    if Device:hasFrontlight() then
        table.insert(last, 1, item(_("Brightness"), function() Device:showLightDialog() end))
    end
    table.insert(rows, last)

    local level, charging = self:battery()
    local status = self:isOffline() and (_("Offline since ") .. (self.last_ok and os.date("%H:%M", self.last_ok) or _("the start"))) or _("Connected")
    dialog = ButtonDialog:new{
        title = _("Kindle Dash") .. "  ·  " .. status .. (level and ("  ·  " .. level .. "%" .. (charging and _(" charging") or "")) or ""),
        title_align = "center",
        width_factor = 0.96,
        buttons = rows,
        tap_close_callback = function() self.dialog = nil end,
    }
    self.dialog = dialog
    UIManager:show(dialog)
end

return View
