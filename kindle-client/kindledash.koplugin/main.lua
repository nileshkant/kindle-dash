local ConfirmBox = require("ui/widget/confirmbox")
local DataStorage = require("datastorage")
local Dispatcher = require("dispatcher")
local InfoMessage = require("ui/widget/infomessage")
local InputDialog = require("ui/widget/inputdialog")
local LuaSettings = require("luasettings")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local logger = require("logger")
local _ = require("gettext")
-- KOReader only puts this folder on the search path while the plugin loads, so load everything now.
local Net = require("kindledash_net")
local View = require("kindledash_view")

local CONF = "/mnt/us/kindle-dash.conf"
local DEFAULT_URL = "http://192.168.1.10:8080"
local PLUGIN_DIR = debug.getinfo(1, "S").source:match("^@(.*)/[^/]*$") or "."

local function read_file(path)
    local f = io.open(path, "rb")
    if not f then return nil end
    local data = f:read("*a")
    f:close()
    return data
end

local VERSION = (read_file(PLUGIN_DIR .. "/VERSION") or ""):gsub("%s+", "")

-- --- settings ---------------------------------------------------------------------------

local Settings = { file = nil }

function Settings:open()
    if self.file then return end
    self.file = LuaSettings:open(DataStorage:getSettingsDir() .. "/kindledash.lua")
    if not self:get("device_id") then
        math.randomseed(os.time())
        self:set("device_id", ("kindle-%06x"):format(math.random(0, 0xFFFFFF)))
    end
    -- The conf file is written by the deploy script. It wins whenever it says something new.
    local conf = read_file(CONF) or ""
    local url = conf:match('\n%s*SERVER_URL%s*=%s*"([^"]+)"') or conf:match('^%s*SERVER_URL%s*=%s*"([^"]+)"')
    if url and url ~= self:get("conf_url") then
        self:set("conf_url", url)
        self:set("server_url", url)
    end
    local token = conf:match('\n%s*TOKEN%s*=%s*"([^"]*)"')
    if token and token ~= "" and token ~= self:get("conf_token") then
        self:set("conf_token", token)
        self:set("token", token)
    end
    if not self:get("server_url") then self:set("server_url", DEFAULT_URL) end
end

function Settings:get(key)
    return self.file:readSetting(key)
end

function Settings:set(key, value)
    if self.file:readSetting(key) == value then return end
    self.file:saveSetting(key, value)
    self.file:flush()
end

-- --- plugin --------------------------------------------------------------------------------

local KindleDash = WidgetContainer:extend{
    name = "kindledash",
    is_doc_only = false,
}

local current -- the one open dashboard, if any
local autostarted = false

function KindleDash:onDispatcherRegisterActions()
    Dispatcher:registerAction("kindledash_open", { category = "none", event = "KindleDashOpen", title = _("Kindle Dash"), general = true })
end

function KindleDash:init()
    Settings:open()
    self:onDispatcherRegisterActions()
    self.ui.menu:registerToMainMenu(self)
    if Settings:get("autostart") and not autostarted and not self.ui.document then
        autostarted = true
        if Settings:get("starting") then
            -- The last automatic start never settled. Stay out of the way instead of trapping the reader.
            Settings:set("starting", nil)
            Settings:set("autostart", nil)
            logger.warn("KindleDash: the last automatic start did not finish, so it has been turned off")
            return
        end
        Settings:set("starting", true)
        UIManager:scheduleIn(2, function() self:open() end)
        UIManager:scheduleIn(30, function() Settings:set("starting", nil) end)
    end
end

function KindleDash:open()
    if current then return end
    current = View:new{
        settings = Settings,
        local_version = VERSION,
        auto_suspend = self.ui.autosuspend,
        update_plugin = function() self:updatePlugin() end,
        on_closed = function()
            current = nil
            Settings:set("starting", nil)
        end,
    }
    UIManager:show(current, "full")
end

function KindleDash:onKindleDashOpen()
    self:open()
    return true
end

function KindleDash:tell(text, timeout)
    UIManager:show(InfoMessage:new{ text = text, timeout = timeout })
end

function KindleDash:askForAddress()
    local dialog
    dialog = InputDialog:new{
        title = _("Address of the computer running Kindle Dash"),
        input = Settings:get("server_url"),
        input_hint = DEFAULT_URL,
        buttons = { {
            { text = _("Cancel"), id = "close", callback = function() UIManager:close(dialog) end },
            { text = _("Save"), is_enter_default = true, callback = function()
                local url = dialog:getInputText():gsub("^%s+", ""):gsub("[%s/]+$", "")
                if url ~= "" and not url:match("^https?://") then url = "http://" .. url end
                if not url:match("^https?://[%w%.%-_]+:?%d*$") then
                    self:tell(_("That does not look like an address. Example: ") .. DEFAULT_URL)
                    return
                end
                UIManager:close(dialog)
                Settings:set("server_url", url)
                Settings:set("server_id", nil)
                self:tell(_("Saved."), 2)
            end },
        } },
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

function KindleDash:askForToken()
    local dialog
    dialog = InputDialog:new{
        title = _("Access token of the server (KD_TOKEN)"),
        input = Settings:get("token") or "",
        buttons = { {
            { text = _("Cancel"), id = "close", callback = function() UIManager:close(dialog) end },
            { text = _("Save"), is_enter_default = true, callback = function()
                local token = dialog:getInputText():gsub("%s+", "")
                UIManager:close(dialog)
                Settings:set("token", token ~= "" and token or nil)
                self:tell(_("Saved."), 2)
            end },
        } },
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

function KindleDash:findComputer()
    local note = InfoMessage:new{ text = _("Looking for Kindle Dash on this Wi-Fi…") }
    UIManager:show(note)
    local port = tonumber(Settings:get("server_url"):match(":(%d+)$")) or 8080
    Net.discover(port, nil, function(url, id)
        UIManager:close(note)
        if url then
            Settings:set("server_url", url)
            Settings:set("server_id", id)
            self:tell(_("Found it at ") .. url)
        else
            self:tell(_("Nothing found. Check that Kindle Dash is running and that both devices use the same Wi-Fi."))
        end
    end)
end

-- Replace this plugin with the copy on the server. Nothing is touched until every file has arrived,
-- matches its checksum and compiles.
function KindleDash:updatePlugin()
    local sha2 = require("ffi/sha2")
    local base = Settings:get("server_url"):gsub("/+$", "")
    local token = Settings:get("token")
    local headers = token and token ~= "" and { ["X-Kindle-Token"] = token } or nil
    local note = InfoMessage:new{ text = _("Updating Kindle Dash…") }
    UIManager:show(note)
    local function stop(message)
        UIManager:close(note)
        self:tell(message)
    end
    local function install(files)
        for name, data in pairs(files) do
            if name:match("%.lua$") then
                local ok, err = loadstring(data, name)
                if not ok then return stop(_("The update is damaged and was not installed.") .. "\n" .. tostring(err)) end
            end
        end
        for name, data in pairs(files) do
            local f = io.open(PLUGIN_DIR .. "/" .. name .. ".new", "wb")
            local written = f and f:write(data)
            if f then f:close() end
            if not written then
                for other in pairs(files) do os.remove(PLUGIN_DIR .. "/" .. other .. ".new") end
                return stop(_("There is no room to install the update."))
            end
        end
        for name in pairs(files) do os.rename(PLUGIN_DIR .. "/" .. name .. ".new", PLUGIN_DIR .. "/" .. name) end
        UIManager:close(note)
        UIManager:show(ConfirmBox:new{
            text = _("Kindle Dash has been updated. Restart KOReader to use the new version."),
            ok_text = _("Restart now"),
            ok_callback = function()
                if current then current:close() end
                UIManager:restartKOReader()
            end,
        })
    end
    Net.request{ url = base .. "/plugin/manifest", headers = headers, callback = function(code, _h, body, err)
        if code ~= 200 then return stop(_("Could not download the update: ") .. (err or tostring(code))) end
        local wanted, files = {}, {}
        for name, sum in body:gmatch("FILE ([%w_]+%.?%w*) (%x+) %d+") do table.insert(wanted, { name = name, sum = sum }) end
        if #wanted == 0 then return stop(_("The server has no plugin files.")) end
        local function fetch(i)
            local item = wanted[i]
            if not item then return install(files) end
            Net.request{ url = base .. "/plugin/file?name=" .. item.name, headers = headers, callback = function(status, _h2, data, problem)
                if status ~= 200 or sha2.md5(data) ~= item.sum then
                    return stop(_("Could not download the update: ") .. (problem or item.name))
                end
                files[item.name] = data
                fetch(i + 1)
            end }
        end
        fetch(1)
    end }
end

function KindleDash:addToMainMenu(menu_items)
    menu_items.kindle_dash = {
        text = _("Kindle Dash"),
        sorting_hint = "tools",
        sub_item_table = {
            { text = _("Open the dashboard"), callback = function() self:open() end },
            {
                text = _("Open automatically with KOReader"),
                checked_func = function() return Settings:get("autostart") == true end,
                callback = function() Settings:set("autostart", not Settings:get("autostart") or nil) end,
                separator = true,
            },
            {
                text_func = function() return _("Computer: ") .. Settings:get("server_url"):gsub("^http://", "") end,
                keep_menu_open = true,
                callback = function() self:askForAddress() end,
            },
            { text = _("Access token"), keep_menu_open = true, callback = function() self:askForToken() end },
            { text = _("Find my computer"), keep_menu_open = true, callback = function() self:findComputer() end },
            {
                text_func = function()
                    local latest = Settings:get("server_plugin")
                    if latest and latest ~= VERSION then return _("Update plugin to ") .. latest end
                    return _("Plugin version ") .. VERSION
                end,
                enabled_func = function()
                    local latest = Settings:get("server_plugin")
                    return latest ~= nil and latest ~= VERSION
                end,
                callback = function() self:updatePlugin() end,
            },
        },
    }
end

return KindleDash
