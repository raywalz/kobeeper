--[[--
Beeper client for KOReader.

Shows your Beeper chats (WhatsApp, Signal, iMessage, …) from a KOBeeper bridge
and lets you read and answer them. The bridge holds the Beeper token and does
all the Beeper-specific work; this plugin draws what it gets.

Much of it comes from T3 KOde (staying connected, the full-screen view, the
text box, background checks), reshaped for chats.

@module koplugin.beeper
--]]

local ButtonDialog = require("ui/widget/buttondialog")
local ConfirmBox = require("ui/widget/confirmbox")
local DataStorage = require("datastorage")
local Device = require("device")
local Dispatcher = require("dispatcher")
local ImageViewer = require("ui/widget/imageviewer")
local InfoMessage = require("ui/widget/infomessage")
local InputDialog = require("ui/widget/inputdialog")
local LuaSettings = require("luasettings")
local Menu = require("ui/widget/menu")
local NetworkMgr = require("ui/network/manager")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local lfs = require("libs/libkoreader-lfs")
local logger = require("logger")
local socket = require("socket")
local _ = require("gettext")
local T = require("ffi/util").template

local Api = require("beeper_api")
local Gestures = require("beeper_gestures")
local Keyboard = require("beeper_keyboard")
local PdfView = require("beeper_pdfview")
local ThreadView = require("beeper_threadview")

local MODULES = { "beeper_api", "beeper_gestures", "beeper_emoji", "beeper_keyboard", "beeper_pdfview",
                  "beeper_threadview" }
local LIST_LIMIT = 30
local POLL_LIST = 30 -- seconds between checks of the chat list while it's on screen
local POLL_CHAT = 15 -- seconds between checks of an open chat
local RING_POLL = 3 -- seconds between checks for notes from an Index 01 ring, while open

local FILTER_TITLE = {
    inbox = _("KOBeeper"),
    unread = _("KOBeeper: unread"),
    archived = _("KOBeeper: archived"),
}

local Beeper = WidgetContainer:extend{
    name = "beeper",
    is_doc_only = false,
}

local bridge_api -- the plugin's Api (set by Beeper:makeApi), to check the bridge answers

-- ---------------------------------------------------------------------------
-- setup

function Beeper:init()
    self.settings = LuaSettings:open(DataStorage:getSettingsDir() .. "/beeper.lua")
    self.drafts = self.drafts or {}
    if self:emojiPictures() then self:setupEmojiFont() end
    self:makeApi()
    Dispatcher:registerAction("beeper_open", {
        category = "none", event = "BeeperOpen", title = _("KOBeeper chats"), general = true,
    })
    Dispatcher:registerAction("beeper_reload", {
        category = "none", event = "BeeperReload", title = _("Reload KOBeeper"), general = true,
    })
    self.ui.menu:registerToMainMenu(self)
end

function Beeper:makeApi()
    self.api = Api.new(self.settings:readSetting("bridge_url"), self.settings:readSetting("bridge_token"),
        { emoji = self:emojiPictures() and 1 or nil })
    bridge_api = self.api
end

--- The text boxes' keyboard: "ios" (the default), "android", or "koreader" (KOReader's own).
function Beeper:keyboardStyle()
    return self.settings:readSetting("keyboard") or "ios"
end

local KEYBOARD_NEXT = { ios = "android", android = "koreader", koreader = "ios" }
local KEYBOARD_NAMES = {
    ios = _("Keyboard: iOS style"),
    android = _("Keyboard: Android style"),
    koreader = _("Keyboard: KOReader's"),
}

--- The InputText class for KOBeeper's text boxes (nil: KOReader's, with its keyboard).
function Beeper:inputClass()
    return Keyboard.inputClass(self:keyboardStyle())
end

--- Emoji as pictures (the bundled Noto Emoji font) rather than names (on unless turned off).
function Beeper:emojiPictures()
    return self.settings:nilOrTrue("emoji_pictures")
end

local EMOJI_FONT = "NotoEmoji-Regular.ttf"

--- Make the bundled emoji font available: to KOReader's own text (lists, dialogs) as a
--- fallback font, and to the chat view's HTML as a file next to the images.
function Beeper:setupEmojiFont()
    local dir = self.path or ""
    if dir:sub(1, 1) ~= "/" then dir = lfs.currentdir() .. "/" .. dir end
    local font = dir .. "/" .. EMOJI_FONT
    if lfs.attributes(font, "mode") ~= "file" then return end
    local ok, Font = pcall(require, "ui/font")
    if ok and type(Font.fallbacks) == "table" then
        -- Font:getFace looks in KOReader's fonts folder (fontdir/<name>); climbing out of it
        -- reaches this absolute path from wherever that folder is.
        local name = string.rep("../", 24) .. font:sub(2)
        local present, at = false, #Font.fallbacks + 1
        for i, f in ipairs(Font.fallbacks) do
            if f == name then present = true end
            if f == "freefont/FreeSans.ttf" and at > i then at = i end
        end
        if not present then
            table.insert(Font.fallbacks, at, name)
            -- Faces already in use keep their list of fallbacks: make them look again.
            for _k, face in pairs(Font.faces or {}) do face.fallbacks = nil end
        end
        Keyboard.emoji = true -- the keyboards' emoji keys can show now
    end
    self.emoji_font_path = font
end

--- The chat view's stylesheet loads the font from the folder its images are in.
function Beeper:placeEmojiFont(dir)
    local src = self.emoji_font_path
    if not src then return end
    local dest = dir .. "/kobeeper-emoji.ttf"
    if lfs.attributes(dest, "size") == lfs.attributes(src, "size") then return end
    local fin = io.open(src, "rb")
    local fout = fin and io.open(dest .. ".part", "wb")
    if fout then
        fout:write(fin:read("*a"))
        fout:close()
        os.rename(dest .. ".part", dest)
    end
    if fin then fin:close() end
end

-- Near the top of the Tools tab (after T3 KOde, if it's there), in both the file browser
-- and the reader. Done once per process.
local function placeInTools()
    for _i, name in ipairs({ "ui/elements/filemanager_menu_order", "ui/elements/reader_menu_order" }) do
        local ok, order = pcall(require, name)
        if ok and type(order) == "table" and type(order.tools) == "table" then
            local present, after = false, 0
            for j, id in ipairs(order.tools) do
                if id == "beeper" then present = true end
                if id == "t3" then after = j end
            end
            if not present then table.insert(order.tools, after + 1, "beeper") end
        end
    end
end

function Beeper:addToMainMenu(menu_items)
    placeInTools()
    menu_items.beeper = {
        text = _("KOBeeper"),
        callback = function() self:onBeeperOpen() end,
    }
end

--- Opening a chat marks it read in Beeper (on unless turned off).
function Beeper:markReadOnOpen()
    return self.settings:nilOrTrue("mark_read")
end

function Beeper:showSettings()
    local dialog
    local function reopen()
        UIManager:close(dialog)
        self:showSettings()
    end
    local url = self.settings:readSetting("bridge_url")
    local token = self.settings:readSetting("bridge_token")
    local rows = {
            {{
                text = self:markReadOnOpen() and _("Opening a chat marks it read: on")
                    or _("Opening a chat marks it read: off"),
                callback = function()
                    self.settings:saveSetting("mark_read", not self:markReadOnOpen())
                    self.settings:flush()
                    reopen()
                end,
            }},
            {{
                text = self:emojiPictures() and _("Emoji: pictures") or _("Emoji: names, like (thumbs up)"),
                callback = function()
                    self.settings:saveSetting("emoji_pictures", not self:emojiPictures())
                    self.settings:flush()
                    if self:emojiPictures() then self:setupEmojiFont() end
                    self:makeApi()
                    reopen()
                end,
            }},
            {{
                text = KEYBOARD_NAMES[self:keyboardStyle()] or KEYBOARD_NAMES.ios,
                callback = function()
                    self.settings:saveSetting("keyboard", KEYBOARD_NEXT[self:keyboardStyle()] or "ios")
                    self.settings:flush()
                    reopen()
                end,
            }},
            {{
                text = T(_("Bridge address: %1"), (url and url ~= "") and url or _("not set")),
                callback = function()
                    UIManager:close(dialog)
                    self:editSetting("bridge_url", _("Bridge address"), "http://100.64.0.1:8788", false)
                end,
            }},
            {{
                text = T(_("Bridge token: %1"), (token and token ~= "") and _("set") or _("not set")),
                callback = function()
                    UIManager:close(dialog)
                    self:editSetting("bridge_token", _("Bridge token"), "", true)
                end,
            }},
            {{ text = _("Close"), callback = function() UIManager:close(dialog) end }},
    }
    local ring_row = self:ringTranscriptionRow(reopen)
    if ring_row then table.insert(rows, #rows, ring_row) end
    dialog = ButtonDialog:new{
        title = _("KOBeeper settings"),
        buttons = rows,
    }
    UIManager:show(dialog)
end

function Beeper:editSetting(key, title, hint, secret)
    local dialog
    dialog = InputDialog:new{
        title = title,
        input = self.settings:readSetting(key) or "",
        input_hint = hint,
        text_type = secret and "password" or nil,
        inputtext_class = self:inputClass(),
        buttons = {{
            { text = _("Cancel"), id = "close", callback = function() UIManager:close(dialog) end },
            {
                text = _("Save"),
                is_enter_default = true,
                callback = function()
                    local value = dialog:getInputText():gsub("^%s+", ""):gsub("%s+$", "")
                    self.settings:saveSetting(key, value)
                    self.settings:flush()
                    self:makeApi()
                    UIManager:close(dialog)
                end,
            },
        }},
    }
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

-- ---------------------------------------------------------------------------
-- helpers

local function notify(text, timeout)
    UIManager:show(InfoMessage:new{ text = text, timeout = timeout or 4 })
end

--- The settings row for the ring's transcription (shared with T3 KOde, through the ring
--- service): OpenAI, or the iPhone's own, which the Pebble app sends with each note when
--- its "What to send" includes the transcription. Nil without a ring.
function Beeper:ringTranscriptionRow(reopen)
    if not self.ring_on then return nil end
    local ok, ring = self.api:ringSettings()
    if not ok then
        return {{
            text = _("Ring transcription: couldn't ask (tap to retry)"),
            callback = reopen,
        }}
    end
    local phone = ring.transcriber == "phone" or ring.openai ~= true
    local text = phone and _("Ring transcription: iPhone") or _("Ring transcription: OpenAI")
    -- The last note came without the phone's words: OpenAI is doing it for now.
    if phone and ring.openai == true and ring.phone_text_seen == false then
        text = _("Ring transcription: iPhone (none sent yet, so OpenAI)")
    end
    return {{
        text = text,
        callback = function()
            if ring.openai ~= true then
                return notify(_("Only the iPhone's: the ring service has no OpenAI key."), 3)
            end
            local done, err = self.api:setRingTranscriber(phone and "openai" or "phone")
            if not done then return notify(err) end
            reopen()
        end,
    }}
end

local function str(v)
    return type(v) == "string" and v or nil
end

-- Staying connected. KOReader turns Wi-Fi off before the Kobo sleeps and, unless its
-- "Restore Wi-Fi connection on resume" is on, leaves it off on waking. So a request
-- turns Wi-Fi back on first, and waking up with Beeper open reconnects (onResume).

local function offline()
    return Device:hasWifiToggle() and not NetworkMgr:isConnected()
end

--- Blocking, like the requests themselves: turn Wi-Fi on and wait up to 30 s for an
--- address, then up to 20 s for the bridge. Returns true once connected.
local function ensureConnected()
    if not offline() then return true end
    local msg = InfoMessage:new{ text = _("Wi-Fi is off. Reconnecting…"), dismissable = false }
    UIManager:show(msg)
    UIManager:forceRePaint()
    if not NetworkMgr.pending_connection then
        local ok, err = pcall(NetworkMgr.enableWifi, NetworkMgr, nil, false)
        if not ok then logger.warn("beeper: enabling Wi-Fi failed", err) end
    end
    local deadline = os.time() + 30
    while not NetworkMgr:isConnected() and os.time() < deadline do socket.sleep(0.25) end
    local connected = NetworkMgr:isConnected()
    if connected and bridge_api then
        deadline = os.time() + 20
        while not bridge_api:health() and os.time() < deadline do socket.sleep(1) end
    end
    UIManager:close(msg)
    logger.info("beeper: reconnected:", connected)
    return connected
end

--- Run fn while showing a short "working" message, so a slow call doesn't look like a freeze.
--- Every call to the bridge goes through here, so this is also where Wi-Fi comes back on.
local function withBusy(text, fn)
    if not ensureConnected() then
        return false, _("Couldn't connect to Wi-Fi. Check it's on and in range, then try again.")
    end
    local msg = InfoMessage:new{ text = text, dismissable = false }
    UIManager:show(msg)
    UIManager:forceRePaint()
    local ok, a, b, c = pcall(fn)
    UIManager:close(msg)
    if not ok then
        logger.err("beeper:", a)
        return false, tostring(a)
    end
    return a, b, c
end

local utc_offset
local function parseIso(s)
    if type(s) ~= "string" then return nil end
    local y, mo, d, h, mi, sec = s:match("^(%d+)-(%d+)-(%d+)T(%d+):(%d+):(%d+)")
    if not y then return nil end
    if not utc_offset then
        local now = os.time()
        utc_offset = os.difftime(now, os.time(os.date("!*t", now)))
    end
    return os.time{ year = y, month = mo, day = d, hour = h, min = mi, sec = sec } + utc_offset
end

--- "now", "5m", "3h", "Tue", "12 Nov": how long ago, short enough for the list's right edge.
local function ago(iso)
    local t = parseIso(iso)
    if not t then return "" end
    local s = os.difftime(os.time(), t)
    if s < 60 then return _("now") end
    if s < 3600 then return T(_("%1m"), math.floor(s / 60)) end
    if s < 86400 then return T(_("%1h"), math.floor(s / 3600)) end
    if s < 6 * 86400 then return os.date("%a", t) end
    return (os.date("%d %b", t):gsub("^0", ""))
end

-- ---------------------------------------------------------------------------
-- the chat list

function Beeper:onBeeperOpen()
    self:showList(self.filter or "inbox")
    return true
end

--- Woken up with Beeper open: if KOReader isn't bringing Wi-Fi back itself, turn it on.
--- The open chat or list then refreshes (onNetworkConnected).
function Beeper:onResume()
    if not (self.viewer or self.list) then return end
    UIManager:scheduleIn(2, function()
        if not (self.viewer or self.list) or not offline() then return end
        if NetworkMgr:isWifiOn() or NetworkMgr.pending_connection then return end
        logger.info("beeper: woke with Wi-Fi off, reconnecting")
        NetworkMgr:turnOnWifiAndWaitForConnection(function() end)
    end)
end

--- Wi-Fi is back: check the open chat or list now rather than at the next poll.
function Beeper:onNetworkConnected()
    local poll = self.viewer and self.chat_poll or (not self.viewer and self.list_poll)
    if poll then
        UIManager:unschedule(poll)
        UIManager:scheduleIn(3, poll)
    end
end

function Beeper:listItems(body)
    local items = {}
    if str(body.notice) then
        table.insert(items, { text = "! " .. str(body.notice), bold = true })
    end
    for _i, c in ipairs(body.chats or {}) do
        local unread = (tonumber(c.unread) or 0) > 0 or c.marked_unread == true
        local title = str(c.title) or _("Untitled chat")
        if c.pinned == true then title = "▪ " .. title end
        local preview = str(c.preview)
        local count = tonumber(c.unread) or 0
        local right = {}
        if count > 0 then table.insert(right, tostring(count)) end
        if str(c.net) and c.net ~= "" then table.insert(right, c.net) end
        table.insert(right, ago(c.updated))
        table.insert(items, {
            text = (unread and "● " or "    ") .. title .. (preview and preview ~= "" and ("  —  " .. preview) or ""),
            mandatory = table.concat(right, " · "),
            bold = unread and c.muted ~= true,
            dim = c.muted == true or nil,
            callback = function() self:openChat(c.id) end,
            hold_callback = function() self:chatActions(c) end,
        })
    end
    if #items == 0 or (#items == 1 and str(body.notice)) then
        local empty = body.filter == "unread" and _("No unread chats.")
            or body.filter == "archived" and _("No archived chats.") or _("No chats yet.")
        local label = self:accountLabel(body.accounts)
        if label then empty = empty .. " (" .. label .. ")" end
        table.insert(items, { text = empty })
    end
    if body.more == true then
        table.insert(items, {
            text = _("More chats…"),
            callback = function()
                self.list.params.limit = self.list.params.limit + LIST_LIMIT
                pcall(function() self:refreshList(true) end)
            end,
        })
    end
    -- A new release (or a plugin older than its bridge) goes on top.
    local update = type(body.update) == "table" and self:updateRow(body.update) or nil
    if update then table.insert(items, 1, update) end
    return items
end

function Beeper:listTitle(body)
    local title = FILTER_TITLE[body.filter] or FILTER_TITLE.inbox
    local unread = tonumber(body.unread) or 0
    local label = self:accountLabel(body.accounts)
    if label then title = title .. " · " .. label end
    if body.filter == "inbox" and unread > 0 then title = T(_("%1 (%2 unread)"), title, unread) end
    return title
end

--- The account the list is narrowed to (an id from the bridge's `accounts`), or nil for
--- all of them. Kept in the settings, so the list opens the way it was left.
function Beeper:setAccount(account)
    self.account = account
    self.settings:saveSetting("account", account)
    self.settings:flush()
end

--- The chosen account's name ("WhatsApp", "Discord @sam1"), or nil with none chosen.
function Beeper:accountLabel(accounts)
    local id = str(self.account)
    if not id then return nil end
    for _i, a in ipairs(type(accounts) == "table" and accounts or {}) do
        if type(a) == "table" and a.id == id then return str(a.label) or id end
    end
    return id
end

function Beeper:showList(filter)
    filter = filter or "inbox"
    self.filter = filter
    if self.account == nil then self.account = self.settings:readSetting("account") end
    local params = { filter = filter, limit = LIST_LIMIT, account = str(self.account) }
    local ok, body = withBusy(_("Loading chats…"), function()
        return self.api:chats(params.filter, params.limit, params.account)
    end)
    if not ok then
        -- With no list there's no menu button, so offer the settings here; a wrong
        -- bridge address or token is the usual cause.
        UIManager:show(ConfirmBox:new{
            text = body,
            ok_text = _("Settings"),
            ok_callback = function() self:showSettings() end,
        })
        return
    end
    if self.list then self:closeList() end
    local menu
    menu = Menu:new{
        title = self:listTitle(body),
        item_table = self:listItems(body),
        is_popout = false,
        is_borderless = true,
        covers_fullscreen = true,
        title_bar_left_icon = "appbar.menu",
        close_callback = function()
            if self.list and self.list.menu == menu then self:closeList() end
        end,
    }
    -- Keep the list open underneath a chat instead of closing on tap.
    menu.onMenuSelect = function(_menu, item)
        if item.callback then item.callback() end
        return true
    end
    menu.onMenuHold = function(_menu, item)
        if item.hold_callback then item.hold_callback() end
        return true
    end
    menu.onLeftButtonTap = function() self:showListActions() end
    Gestures.attach(menu)
    self.list = { menu = menu, v = body.v, params = params, accounts = body.accounts }
    UIManager:show(menu)
    self:scheduleListPoll()
    self.ring_on = body.ring == true
    self:ringSchedule()
end

function Beeper:closeList()
    local list = self.list
    self.list = nil
    if self.list_poll then
        UIManager:unschedule(self.list_poll)
        self.list_poll = nil
    end
    if list then UIManager:close(list.menu) end
end

function Beeper:refreshList(force)
    local list = self.list
    if not list then return end
    local ok, body
    if force then
        ok, body = self.api:chats(list.params.filter, list.params.limit, list.params.account)
    else
        ok, body = self.api:listChangedSince(list.v, list.params.filter, list.params.limit, list.params.account)
        if ok and body.changed ~= true then return end
    end
    if not ok or self.list ~= list then return end
    list.v = body.v
    list.accounts = body.accounts
    if body.ring ~= nil then
        self.ring_on = body.ring == true
        self:ringSchedule()
    end
    local menu = list.menu
    local first = ((menu.page or 1) - 1) * (menu.perpage or 1) + 1
    menu:switchItemTable(self:listTitle(body), self:listItems(body), first)
end

--- Coming back to the list: reload it in full, so the chat just read loses its dot
--- and the times are current.
function Beeper:refreshListOnReturn()
    if not self.list or not NetworkMgr:isConnected() then return end
    pcall(function() self:refreshList(true) end)
    self:scheduleListPoll()
end

function Beeper:scheduleListPoll()
    if self.list_poll then UIManager:unschedule(self.list_poll) end
    self.list_poll = function()
        self.list_poll = nil
        if not self.list then return end
        -- Don't redraw the list while a chat is open on top of it.
        if not self.viewer and not self.typing and NetworkMgr:isConnected() then
            pcall(function() self:refreshList(false) end)
        end
        self:scheduleListPoll()
    end
    UIManager:scheduleIn(POLL_LIST, self.list_poll)
end

--- The list's menu button: which chats to show, settings, reload.
function Beeper:showListActions()
    local dialog
    local function choice(filter, label)
        return {{
            text = (self.filter == filter and "● " or "○ ") .. label,
            callback = function()
                UIManager:close(dialog)
                if self.filter ~= filter then self:showList(filter) end
            end,
        }}
    end
    local buttons = {
        choice("inbox", _("Inbox")),
        choice("unread", _("Unread only")),
        choice("archived", _("Archived")),
    }
    -- Which account: only offered when there's more than one (or one is chosen already).
    local accounts = self.list and type(self.list.accounts) == "table" and self.list.accounts or {}
    if #accounts > 1 or str(self.account) then
        local current = str(self.account)
        local function account_button(id, label)
            return {
                text = (current == id and "● " or "○ ") .. label,
                callback = function()
                    UIManager:close(dialog)
                    if current ~= id then
                        self:setAccount(id)
                        self:showList(self.filter)
                    end
                end,
            }
        end
        local row = { account_button(nil, _("All accounts")) }
        for _i, a in ipairs(accounts) do
            if type(a) == "table" and str(a.id) then
                if #row == 2 then
                    table.insert(buttons, row)
                    row = {}
                end
                table.insert(row, account_button(a.id, str(a.label) or a.id))
            end
        end
        table.insert(buttons, row)
    end
    table.insert(buttons, {{ text = _("Settings"), callback = function()
        UIManager:close(dialog)
        self:showSettings()
    end }})
    table.insert(buttons, {{ text = _("Reload KOBeeper"), callback = function()
        UIManager:close(dialog)
        self:reloadPlugin()
    end }})
    table.insert(buttons, {{ text = _("Close"), callback = function() UIManager:close(dialog) end }})
    dialog = ButtonDialog:new{ title = _("KOBeeper"), buttons = buttons }
    UIManager:show(dialog)
end

--- Hold a chat (in the list, or the title of an open one): mark read or unread, archive.
--- `in_chat`: from an open chat, which closes after archiving or marking unread.
function Beeper:chatActions(c, in_chat)
    local dialog
    local unread = (tonumber(c.unread) or 0) > 0 or c.marked_unread == true
    local function run(action, busy)
        UIManager:close(dialog)
        local ok, err = withBusy(busy, function() return self.api:chatAction(c.id, action) end)
        if not ok then
            notify(err)
            return
        end
        if in_chat and (action == "unread" or action == "archive") and self.viewer then
            self.viewer:onClose() -- back to the list, which refreshes on the way
        else
            pcall(function() self:refreshList(true) end)
        end
    end
    local rows = {}
    if unread then
        table.insert(rows, {{ text = _("Mark read"), callback = function() run("read", _("Marking read…")) end }})
    else
        table.insert(rows, {{ text = _("Mark unread"), callback = function() run("unread", _("Marking unread…")) end }})
    end
    if c.archived == true then
        table.insert(rows, {{ text = _("Move to inbox"), callback = function() run("unarchive", _("Moving…")) end }})
    else
        table.insert(rows, {{ text = _("Archive"), callback = function() run("archive", _("Archiving…")) end }})
    end
    if in_chat then
        table.insert(rows, {{ text = _("Reload KOBeeper"), callback = function()
            UIManager:close(dialog)
            self:reloadPlugin()
        end }})
    end
    table.insert(rows, {{ text = _("Cancel"), callback = function() UIManager:close(dialog) end }})
    dialog = ButtonDialog:new{ title = str(c.title) or _("Chat"), buttons = rows }
    UIManager:show(dialog)
end

-- ---------------------------------------------------------------------------
-- images

local function imageDir()
    local dir = DataStorage:getDataDir() .. "/cache/beeper-images"
    if not lfs.attributes(dir, "mode") then
        lfs.mkdir(DataStorage:getDataDir() .. "/cache")
        lfs.mkdir(dir)
    end
    return dir
end

-- KOReader's image widgets go by file extension, so cached images keep one.
local IMAGE_EXTS = { "jpg", "png", "gif", "webp" }
local EXT_FOR_TYPE = { ["image/png"] = "png", ["image/jpeg"] = "jpg", ["image/gif"] = "gif",
                       ["image/webp"] = "webp" }

local function cachedImage(dir, id)
    for _i, ext in ipairs(IMAGE_EXTS) do
        local name = id .. "." .. ext
        if lfs.attributes(dir .. "/" .. name, "mode") == "file" then return name end
    end
end

--- Download the images in `ids` that aren't cached yet (sized to the screen by the bridge).
--- Returns { [id] = file name in imageDir() } for the ones available.
function Beeper:fetchImages(ids)
    local have = {}
    local dir = imageDir()
    self.image_failed = self.image_failed or {}
    local missing = {}
    for _i, id in ipairs(ids) do
        id = str(id)
        if id and id:match("^%w+$") then
            local name = cachedImage(dir, id)
            if name then
                have[id] = name
            elseif not self.image_failed[id] then
                table.insert(missing, id)
            end
        end
    end
    if #missing == 0 then return have end
    withBusy(_("Loading images…"), function()
        for _i, id in ipairs(missing) do
            have[id] = self:downloadImage(id)
        end
    end)
    return have
end

--- Fetch one image into the cache; returns its file name, or nil.
function Beeper:downloadImage(id)
    local dir = imageDir()
    local tmp = dir .. "/" .. id .. ".download"
    local ok, ctype = self.api:download("/v1/img/" .. id, { w = Device.screen:getWidth() }, tmp)
    local ext = ok and EXT_FOR_TYPE[(tostring(ctype or "")):match("^[^;%s]+")]
    if not ext then
        os.remove(tmp)
        logger.warn("beeper: image", id, ok and ("unsupported type " .. tostring(ctype)) or ctype)
        self.image_failed = self.image_failed or {}
        self.image_failed[id] = true -- don't retry on every redraw
        return nil
    end
    os.rename(tmp, dir .. "/" .. id .. "." .. ext)
    return id .. "." .. ext
end

function Beeper:showImage(id)
    local dir = imageDir()
    local name = cachedImage(dir, id)
    if not name then
        local _ok, fetched = withBusy(_("Loading image…"), function() return true, self:downloadImage(id) end)
        name = fetched
    end
    if not name then
        notify(_("Couldn't load this image."))
        return
    end
    UIManager:show(ImageViewer:new{ file = dir .. "/" .. name, fullscreen = true, with_title_bar = false })
end

--- Swap the bridge's image references for downloaded copies, or a placeholder.
local function placeImages(html, have)
    return (html:gsub('<div class="img"><a href="bk:img:(%w+)"><img([^>]*)/></a></div>', function(id, attrs)
        if have[id] then
            attrs = attrs:gsub('src="bkimg:%w+"', 'src="' .. have[id] .. '"')
            return '<div class="img"><a href="bk:img:' .. id .. '"><img' .. attrs .. '/></a></div>'
        end
        local alt = attrs:match('alt="([^"]*)"') or ""
        return '<p class="att">[' .. (alt ~= "" and alt or "image") .. ']</p>'
    end))
end

-- ---------------------------------------------------------------------------
-- PDFs

local FILES_KEPT = 20 -- PDFs kept on the e-reader, the most recently opened

local function fileDir()
    local dir = DataStorage:getDataDir() .. "/cache/beeper-files"
    if not lfs.attributes(dir, "mode") then
        lfs.mkdir(DataStorage:getDataDir() .. "/cache")
        lfs.mkdir(dir)
    end
    return dir
end

--- Keep the FILES_KEPT most recently opened PDFs, and nothing half-downloaded.
local function pruneFiles(dir)
    local files = {}
    for name in lfs.dir(dir) do
        local path = dir .. "/" .. name
        if name:match("%.part$") then
            os.remove(path)
        elseif name:match("%.pdf$") then
            table.insert(files, { path = path, time = lfs.attributes(path, "modification") or 0 })
        end
    end
    table.sort(files, function(a, b) return a.time > b.time end)
    for i = FILES_KEPT + 1, #files do os.remove(files[i].path) end
end

--- Open the PDF `id` (a bk:file: link), downloading it first if it isn't here yet.
function Beeper:showFile(id, title)
    local dir = fileDir()
    local path = dir .. "/" .. id .. ".pdf"
    if lfs.attributes(path, "mode") ~= "file" then
        local ok, err = withBusy(_("Downloading PDF…"), function()
            return self.api:download("/v1/file/" .. id, nil, path)
        end)
        if not ok then
            notify(T(_("Couldn't download this PDF: %1"), tostring(err)))
            return
        end
    end
    lfs.touch(path) -- recently opened: kept longest
    pruneFiles(dir)
    local shown, why = PdfView.show(path, title or _("PDF"))
    if not shown then
        if why ~= "password" then os.remove(path) end -- a bad download: fetch it again next time
        notify(why == "password" and _("This PDF is locked with a password, so it can't be shown here.")
            or _("This PDF couldn't be opened."))
    end
end

--- The file name a PDF link shows, for the viewer's title.
local function fileTitle(html, id)
    local name = html:match('<a href="bk:file:' .. id .. '">(.-)<br/>')
    if not name then return nil end
    name = name:gsub("<[^>]*>", ""):gsub("&lt;", "<"):gsub("&gt;", ">"):gsub("&quot;", '"')
        :gsub("&#x27;", "'"):gsub("&amp;", "&")
    return name
end

-- ---------------------------------------------------------------------------
-- one chat

local OLDER_LINK = '<div class="more"><a href="bk:older">Earlier messages</a></div>'

--- `b` after `a`, without repeating the day heading `a` ends in.
local function joinChunks(a, b)
    local last
    for day in a:gmatch('<div class="day">(.-)</div>') do last = day end
    local first = b:match('^<div class="day">(.-)</div>')
    if last and first == last then
        b = b:sub(#('<div class="day">' .. first .. '</div>') + 1)
    end
    return a .. b
end

--- Earlier pages loaded for the open chat: { id, older = cursor, chunks = { oldest first } }.
function Beeper:earlierFor(id)
    if not self.earlier or self.earlier.id ~= id then
        self.earlier = { id = id, chunks = {} }
    end
    return self.earlier
end

--- The chat as HTML, earlier pages first, and every image id and message in it.
function Beeper:composeChat(view)
    local earlier = self:earlierFor(view.id)
    local parts = {}
    for _i, chunk in ipairs(earlier.chunks) do table.insert(parts, chunk) end
    table.insert(parts, view)
    local html, images, messages, files = "", {}, {}, {}
    for i, part in ipairs(parts) do
        local h = str(part.html) or ""
        if i > 1 then h = h:gsub(OLDER_LINK, "", 1) end -- only the oldest page links further back
        if i == 1 and #parts > 1 and not earlier.older then h = h:gsub(OLDER_LINK, "", 1) end
        html = joinChunks(html, h)
        for _j, id in ipairs(part.images or {}) do table.insert(images, id) end
        for _j, id in ipairs(part.files or {}) do table.insert(files, id) end
        for _j, m in ipairs(part.messages or {}) do messages[m.id] = m end
    end
    return html, images, messages, files
end

function Beeper:openChat(id)
    local ok, view = withBusy(_("Loading…"), function()
        return self.api:chat(id, { read = self:markReadOnOpen() and 1 or nil })
    end)
    if not ok then
        notify(view)
        return
    end
    self.earlier = nil
    self:showChat(view)
end

--- Where a chat opens: on the page with the first message `view` has that `old` didn't
--- (after sending, or when something arrives), else the first unread one, else the last.
--- Paging is a screen at a time, so "the end" can be a page with one line on it.
local function anchorMessage(view, old)
    local list = view.messages or {}
    if old then
        local seen = {}
        for _i, m in ipairs(old.messages or {}) do seen[m.id] = true end
        for _i, m in ipairs(list) do
            if not seen[m.id] then return m.id end
        end
    end
    if not old and str(view.first_unread) then return view.first_unread end
    return list[#list] and list[#list].id
end

--- opts: update (redraw of the open chat), page (open on it), bottom (go to what's new).
function Beeper:showChat(view, opts)
    opts = opts or {}
    local old = self.viewer
    self.viewer = nil
    local page = opts.page
    if not page and opts.update and not opts.bottom and old and not old:atLastPage() then
        page = old:currentPage() -- reading further up: stay put
    end
    local anchor = not page and anchorMessage(view, opts.update and self.view or nil) or nil
    local html, images, messages, files = self:composeChat(view)
    local wide = { ["bk:older"] = true }
    for _i, id in ipairs(files) do wide["bk:file:" .. id] = true end -- a PDF's whole box is tappable
    self.messages = messages
    self:placeEmojiFont(imageDir())
    local viewer
    viewer = ThreadView:new{
        title = str(view.title) or _("Chat"),
        html = placeImages(html, self:fetchImages(images)),
        resource_dir = imageDir(),
        buttons = self:chatButtons(view, function() viewer:onClose() end),
        start_page = page,
        anchor_uri = anchor and ("bk:msg:" .. anchor) or nil,
        start_at_bottom = true,
        wide_links = wide,
        hold_link_prefix = "bk:msg:", -- hold a message: react, reply, who reacted
        refresh = (opts.update and old) and "ui" or "full",
        title_hold_callback = function() self:chatActions(view, true) end,
        link_callback = function(uri)
            if uri == "bk:older" then
                return UIManager:nextTick(function() self:loadEarlier(view) end)
            end
            local image = uri:match("^bk:img:(%w+)$")
            if image then return self:showImage(image) end
            local file = uri:match("^bk:file:(%w+)$")
            if file then return self:showFile(file, fileTitle(html, file)) end
            local msg = uri:match("^bk:msg:(%w+)$")
            if msg and self.messages[msg] then return self:messageActions(view, self.messages[msg]) end
        end,
        close_callback = function()
            if self.viewer == viewer then
                self:stopChatPoll()
                if self.uncover_check then UIManager:unschedule(self.uncover_check) end
                self.viewer, self.view, self.earlier = nil, nil, nil
                self.held_view, self.uncover_check = nil, nil
                self:refreshListOnReturn()
            end
        end,
    }
    Gestures.attach(viewer)
    self.viewer = viewer
    self.view = view
    -- Show the new view before closing the old one, so nothing underneath flashes through.
    UIManager:show(viewer)
    if old then UIManager:close(old) end
    self:scheduleChatPoll()
end

function Beeper:loadEarlier(view)
    local earlier = self:earlierFor(view.id)
    local cursor = #earlier.chunks > 0 and earlier.older or view.older
    if not str(cursor) then return end
    local ok, chunk = withBusy(_("Loading earlier messages…"), function()
        return self.api:chat(view.id, { before = cursor })
    end)
    if not ok then
        notify(chunk)
        return
    end
    table.insert(earlier.chunks, 1, chunk)
    earlier.older = str(chunk.older)
    -- Open at the top of what just loaded, to read down into what was already there.
    self:showChat(self.view or view, { update = true, page = 1 })
end

function Beeper:stopChatPoll()
    if self.chat_poll then
        UIManager:unschedule(self.chat_poll)
        self.chat_poll = nil
    end
end

--- Whether a window is open over the chat: a menu (a message's, the emoji picker, the
--- chat's), a photo, a notice. Drawing the chat again shows it on top of everything, so a
--- redraw waits while one is (see redrawWhenUncovered).
function Beeper:chatCovered()
    local stack = UIManager._window_stack
    if type(stack) ~= "table" or not self.viewer then return false end
    for i = #stack, 1, -1 do
        if stack[i].widget == self.viewer then return false end
        if stack[i].widget then return true end
    end
    return false
end

--- Once nothing covers the chat, draw what was held back: a newer chat (held_view), or
--- the same one again (chat_stale, for its draft row). The text box does this itself
--- when it closes (endTyping).
function Beeper:redrawWhenUncovered()
    if self.uncover_check then return end
    self.uncover_check = function()
        self.uncover_check = nil
        if not self.view or self.typing then return end
        if self:chatCovered() then return self:redrawWhenUncovered() end
        local held, stale = self.held_view, self.chat_stale
        self.held_view, self.chat_stale = nil, nil
        if held and held.id == self.view.id then
            self:showChat(held, { update = true })
        elseif stale or held then
            self:redrawChat()
        end
    end
    UIManager:scheduleIn(1, self.uncover_check)
end

function Beeper:scheduleChatPoll()
    self:stopChatPoll()
    local view = self.view
    if not view then return end
    self.chat_poll = function()
        self.chat_poll = nil
        if self.view ~= view then return end
        if NetworkMgr:isConnected() then
            local ok, body = self.api:chatChangedSince(view.id, view.v, self:markReadOnOpen())
            if self.view ~= view then return end
            if ok and body.changed == true then
                if self.typing or self:chatCovered() then
                    -- Don't draw over the text box, or a menu or photo opened from the chat
                    -- (the new chat would cover it): show it when that closes.
                    self.held_view = body
                    view.v = body.v
                    if not self.typing then self:redrawWhenUncovered() end
                else
                    self:showChat(body, { update = true })
                    return
                end
            end
        end
        self:scheduleChatPoll()
    end
    UIManager:scheduleIn(POLL_CHAT, self.chat_poll)
end

--- Reply and Close (Close last, as in KOReader's text viewer and dictionary popup, and
--- T3 KOde). Above them, while the chat has an unsent draft (typed, or said to the ring):
--- the draft, to send or clear without opening the text box.
function Beeper:chatButtons(view, close)
    local rows = {{
        {
            text = view.can_send == false and _("Read only") or _("Reply"),
            enabled = view.can_send ~= false,
            callback = function() self:typeReply(view) end,
        },
        { text = _("Close"), callback = close },
    }}
    local draft = view.can_send ~= false and str(self.drafts[view.id])
    if draft and draft:match("%S") then
        local words = select(2, draft:gsub("%S+", ""))
        table.insert(rows, 1, {
            { text = T(_("Draft: %1 words"), words), callback = function() self:typeReply(view) end },
            { text = _("Send"), callback = function() self:sendDraft(view) end },
            { text = _("Clear"), callback = function() self:clearDraft(view) end },
        })
    end
    return rows
end

--- The same reaction, whether or not it has the emoji variation selector (❤️ and ❤).
local function sameReaction(a, b)
    return (a:gsub("\239\184\143", "")) == (b:gsub("\239\184\143", ""))
end

--- What a message's dialog offers to react with: the chat's usual choices, then any
--- other reaction already on the message (to add yours to it). Yours are ticked.
local function reactionChoices(view, m)
    local choices = {}
    local function add(key, label)
        for _i, c in ipairs(choices) do
            if sameReaction(c.key, key) then return end
        end
        table.insert(choices, { key = key, label = label or key })
    end
    for _i, c in ipairs(view.react_choices or {}) do
        if str(c.key) then add(c.key, str(c.label)) end
    end
    for _i, r in ipairs(m.reactions or {}) do
        if str(r.key) then add(r.key, str(r.label)) end
    end
    for _i, c in ipairs(choices) do
        for _j, r in ipairs(m.reactions or {}) do
            if r.you == true and str(r.key) and sameReaction(c.key, r.key) then
                c.key, c.yours = r.key, true -- Beeper's key, to take back exactly that one
            end
        end
    end
    return choices
end

--- Hold a message, or tap its name, time or reactions: react, reply, or see its photo.
--- The dialog lists who reacted with what.
function Beeper:messageActions(view, m)
    local dialog
    local rows = {}
    if view.can_send ~= false then
        -- Emoji as pictures fit six to a row; their names ("(thumbs up)") two.
        local per_row = self:emojiPictures() and 6 or 2
        local row
        for i, c in ipairs(reactionChoices(view, m)) do
            if (i - 1) % per_row == 0 then
                row = {}
                table.insert(rows, row)
            end
            table.insert(row, { text = c.yours and ("✓" .. c.label) or c.label, callback = function()
                UIManager:close(dialog)
                self:react(view, m, c.key, c.yours)
            end })
        end
        local last = {{ text = _("Reply to this"), callback = function()
            UIManager:close(dialog)
            self:typeReply(view, m)
        end }}
        if Keyboard.emoji then -- the emoji font is there, so the picker's buttons can show
            table.insert(last, 1, { text = _("More emoji…"), callback = function()
                UIManager:close(dialog)
                self:pickReaction(view, m)
            end })
        end
        table.insert(rows, last)
    end
    if str(m.image) then
        table.insert(rows, {{ text = _("View photo"), callback = function()
            UIManager:close(dialog)
            self:showImage(m.image)
        end }})
    end
    table.insert(rows, {{ text = _("Cancel"), callback = function() UIManager:close(dialog) end }})
    local who = str(m.sender) and m.sender ~= "" and (m.sender .. ": ") or ""
    local title = who .. (str(m.text) or "")
    if m.reactions and #m.reactions > 0 then
        local lines = {}
        for _i, r in ipairs(m.reactions) do
            local names = {}
            for _j, name in ipairs(r.who or {}) do table.insert(names, str(name) or "") end
            table.insert(lines, (str(r.label) or "") .. "  " .. table.concat(names, ", "))
        end
        title = title .. "\n\n" .. table.concat(lines, "\n")
    end
    dialog = ButtonDialog:new{ title = title, buttons = rows }
    UIManager:show(dialog)
end

local PICK_COLUMNS, PICK_ROWS = 6, 6

--- Any emoji as a reaction: the emoji keyboard's tabs (recent first), a page at a time.
function Beeper:pickReaction(view, m, tab, page)
    local tabs = Keyboard.emojiTabs()
    local current = tabs[1]
    for _i, t in ipairs(tabs) do
        if t.tab == tab then current = t end
    end
    local per_page = PICK_COLUMNS * PICK_ROWS
    local pages = math.max(1, math.ceil(#current.list / per_page))
    page = math.max(1, math.min(page or 1, pages))
    local dialog
    local function go(t, p)
        UIManager:close(dialog)
        self:pickReaction(view, m, t, p)
    end
    local rows, tab_row = {}, {}
    for _i, t in ipairs(tabs) do
        -- The tab you're on is greyed out.
        table.insert(tab_row, { text = t.tab, enabled = t ~= current, callback = function() go(t.tab, 1) end })
    end
    table.insert(rows, tab_row)
    local row
    for i = (page - 1) * per_page + 1, math.min(page * per_page, #current.list) do
        if (i - 1) % PICK_COLUMNS == 0 then
            row = {}
            table.insert(rows, row)
        end
        local e = current.list[i]
        table.insert(row, { text = e, callback = function()
            UIManager:close(dialog)
            Keyboard.rememberEmoji(e)
            self:react(view, m, e)
        end })
    end
    while row and #row < PICK_COLUMNS do table.insert(row, { text = "", enabled = false }) end
    table.insert(rows, {
        { text = "‹", enabled = page > 1, callback = function() go(current.tab, page - 1) end },
        { text = T("%1 / %2", page, pages), enabled = false },
        { text = "›", enabled = page < pages, callback = function() go(current.tab, page + 1) end },
        { text = _("Cancel"), callback = function() UIManager:close(dialog) end },
    })
    local who = str(m.sender) and m.sender ~= "" and m.sender or _("message")
    dialog = ButtonDialog:new{ title = T(_("React to %1"), who), buttons = rows }
    UIManager:show(dialog)
end

--- Add reaction `key` to message `m`, or with `remove`, take it back.
function Beeper:react(view, m, key, remove)
    local ok, result = withBusy(remove and _("Removing reaction…") or _("Reacting…"), function()
        return self.api:react(view.id, m.id, key, remove)
    end)
    if not ok then
        notify(T(_("Couldn't react: %1"), result))
        return
    end
    self:showChat(result, { update = true })
end

-- ---------------------------------------------------------------------------
-- replying

--- `reply_to`: a message row ({id, sender, text}) to answer, or nil.
--- `initial`: text to start with (after a failed send); else this chat's unsent draft.
function Beeper:typeReply(view, reply_to, initial)
    local draft_key = view.id .. (reply_to and (":" .. reply_to.id) or "")
    local title = reply_to and T(_("Reply to %1"), str(reply_to.sender) ~= "" and reply_to.sender or _("message"))
        or T(_("Message %1"), str(view.title) or "")
    self:compose{
        title = title,
        description = reply_to and ("“" .. (str(reply_to.text) or "") .. "”") or nil,
        input = self:takeHeld(initial or self.drafts[draft_key]),
        send_text = _("Send"),
        on_close = function(text, sent)
            -- Typing on an e-reader is slow: never lose what was typed.
            local before = self.drafts[draft_key]
            self.drafts[draft_key] = (not sent and text:match("%S")) and text or nil
            -- The chat's draft row (chatButtons) changes with it.
            if not reply_to and self.drafts[draft_key] ~= before then self.chat_stale = true end
        end,
        on_send = function(text) self:sendMessage(view, text, reply_to) end,
    }
end

function Beeper:sendMessage(view, text, reply_to)
    local ok, result = withBusy(_("Sending…"), function()
        return self.api:send(view.id, text, reply_to and reply_to.id or nil)
    end)
    if ok then
        self:showChat(result, { update = true, bottom = true })
        return
    end
    UIManager:show(ConfirmBox:new{
        text = T(_("Couldn't send: %1"), result),
        ok_text = _("Edit and retry"),
        cancel_text = _("Keep as draft"),
        ok_callback = function() self:typeReply(view, reply_to, text) end,
        cancel_callback = function()
            self.drafts[view.id .. (reply_to and (":" .. reply_to.id) or "")] = text
        end,
    })
end

--- A text box that fills the screen (full width, down to the keyboard). The chat behind it
--- is held still while it's open (background checks don't redraw over it).
function Beeper:compose(o)
    local dialog
    local function send()
        local text = dialog:getInputText()
        if not text:match("%S") then return end
        dialog._bk_sent = true
        UIManager:close(dialog)
        o.on_send(text)
    end
    dialog = InputDialog:new{
        title = o.title,
        description = o.description,
        input = o.input or "",
        input_hint = o.hint,
        allow_newline = true,
        width = Device.screen:getWidth(),
        use_available_height = true,
        inputtext_class = self:inputClass(),
        bk_prose = true, -- sentence capitals and ". " on the iOS- and Android-style keyboards
        buttons = {{
            { text = _("Cancel"), id = "close", callback = function() UIManager:close(dialog) end },
            { text = o.send_text, is_enter_default = true, callback = send },
        }},
    }
    dialog.onCloseWidget = function(d)
        if self.box and self.box.dialog == d then self.box = nil end
        if o.on_close then o.on_close(d:getInputText(), d._bk_sent) end
        InputDialog.onCloseWidget(d)
        self:endTyping(d._bk_sent)
    end
    self.typing = true
    self.box = { dialog = dialog, send = send } -- for words from the ring
    UIManager:show(dialog)
    dialog:onShowKeyboard()
end

--- The text box closed: show any chat update that arrived while it was open.
--- `sent`: the caller shows the result of sending, which is newer, so drop the held one.
function Beeper:endTyping(sent)
    self.typing = false
    local held = self.held_view
    self.held_view = nil
    local stale = self.chat_stale
    self.chat_stale = nil
    if sent or not (held or stale) then return end
    UIManager:nextTick(function()
        if not self.view or self.typing then return end
        if held and held.id == self.view.id then
            self:showChat(held, { update = true })
        elseif stale then
            self:redrawChat()
        end
    end)
end

-- ---------------------------------------------------------------------------
-- dictation from a Pebble Index 01 ring
--
-- Hold the ring's button and talk. The Index ring service on the bridge's machine takes
-- the Pebble app's webhook; while KOBeeper is open it asks the bridge for notes every few
-- seconds, which claims them, so T3 KOde (same ring, same service) doesn't get them too.
-- The words go into the open text box; else into the open chat's draft, shown as a row
-- with Send and Clear; else they're held for the next text box. A note ending in "send
-- it", or one made with double-click and hold, sends. "Scratch that" clears.

local function joinWords(a, b)
    a = str(a) and a:gsub("%s+$", "") or ""
    b = str(b) and b:gsub("^%s+", "") or ""
    if a == "" then return b end
    if b == "" then return a end
    return a .. (a:match("\n$") and "" or " ") .. b
end

--- `text`, with any words held from the ring after it (and no longer held).
function Beeper:takeHeld(text)
    local held = self.ring_held
    self.ring_held = nil
    if not held then return text end
    return joinWords(text, held)
end

function Beeper:ringSchedule()
    if self.ring_poll then return end
    self.ring_poll = function()
        self.ring_poll = nil
        -- Only while KOBeeper is open; opening the list again starts it again.
        if not self.ring_on or not (self.list or self.viewer) then return end
        if NetworkMgr:isConnected() then
            local ok, err = pcall(function() self:ringPoll() end)
            if not ok then logger.warn("beeper: ring poll failed", err) end
        end
        self:ringSchedule()
    end
    UIManager:scheduleIn(RING_POLL, self.ring_poll)
end

--- Whether KO Beeper is the app in front: one of its windows (the list, the chat, the
--- box) is above every full-screen window. Another app over it (T3 KOde over the chat
--- list, say) leaves KO Beeper alive underneath, and a note taken then would land here
--- instead of in the box you're looking at.
function Beeper:inFront()
    local stack = UIManager._window_stack
    if type(stack) ~= "table" then return true end
    local mine = {}
    if self.list then mine[self.list.menu] = true end
    if self.viewer then mine[self.viewer] = true end
    if self.box then mine[self.box.dialog] = true end
    for i = #stack, 1, -1 do
        local widget = stack[i].widget
        if mine[widget] then return true end
        if widget and widget.covers_fullscreen then return false end
    end
    return false
end

function Beeper:ringPoll()
    -- Not while another app is in front: the note stays unclaimed for that app.
    if not self:inFront() then return end
    -- Saved, so notes taken already don't come back after a restart. The first time,
    -- the ring service has the last ten minutes' worth not taken by T3 KOde.
    local after = self.ring_after or tonumber(self.settings:readSetting("ring_after")) or 0
    self.ring_after = after
    local ok, body, code = self.api:ring(after)
    if not ok then
        if code == 404 then self.ring_on = false end -- the bridge's ring was turned off
        return
    end
    for _i, e in ipairs(type(body.events) == "table" and body.events or {}) do
        if e.kind == "text" and str(e.text) then
            self:ringText(e.text)
        elseif e.kind == "send" then
            self:ringSend()
        elseif e.kind == "clear" then
            self:ringClear()
        elseif e.kind == "test" then
            notify(_("Your Index 01 reached KOBeeper."), 3)
        end
    end
    -- Saved after the notes are used: if KOReader stops halfway, they come again.
    local last = tonumber(body.last) or after
    if last ~= after then
        self.ring_after = last
        self.settings:saveSetting("ring_after", last)
        self.settings:flush()
    end
end

--- The chat the ring's words are for: the open one, if you can write in it.
function Beeper:ringChat()
    local view = self.view
    if view and self.viewer and view.can_send ~= false then return view end
end

--- The open chat again, as it was (for its draft row): where you were reading, or at the end.
function Beeper:redrawChat()
    local viewer = self.viewer
    if self.view and viewer and not self.typing and self:chatCovered() then
        self.chat_stale = true
        return self:redrawWhenUncovered()
    end
    if self.view and viewer and not self.typing then
        self:showChat(self.view, { update = true, page = not viewer:atLastPage() and viewer:currentPage() or nil })
    end
end

function Beeper:ringText(text)
    local box = self.box
    if box then
        box.dialog:setInputText(joinWords(box.dialog:getInputText(), text), nil, false)
        return
    end
    local view = self:ringChat()
    if view then
        self.drafts[view.id] = joinWords(self.drafts[view.id], text)
        self:redrawChat()
        return
    end
    self.ring_held = joinWords(self.ring_held, text)
    notify(T(_("Held for your next message: “%1”"), self.ring_held), 4)
end

function Beeper:ringSend()
    local box = self.box
    if box then
        box.send()
        return
    end
    local view = self:ringChat()
    if view and str(self.drafts[view.id]) and self.drafts[view.id]:match("%S") then
        self:sendDraft(view)
    elseif self.ring_held then
        notify(_("Open a chat to send what you said."), 4)
    end
end

function Beeper:ringClear()
    local box = self.box
    if box then
        box.dialog:setInputText("", nil, false)
        return
    end
    local view = self:ringChat()
    if view and self.drafts[view.id] then
        self:clearDraft(view)
    elseif self.ring_held then
        self.ring_held = nil
        notify(_("Cleared."), 2)
    end
end

function Beeper:sendDraft(view)
    local text = self.drafts[view.id]
    if not (str(text) and text:match("%S")) then return end
    -- Kept if sending fails: sendMessage offers "Keep as draft" or "Edit and retry".
    self.drafts[view.id] = nil
    self:sendMessage(view, text)
end

function Beeper:clearDraft(view)
    self.drafts[view.id] = nil
    self:redrawChat()
end

-- ---------------------------------------------------------------------------
-- reloading

function Beeper:onBeeperReload()
    self:reloadPlugin()
    return true
end

--- Load the plugin's code again (after new files were copied over) without restarting
--- KOReader, then reopen the list and chat that were open. If the new code doesn't load,
--- the old code keeps running.
function Beeper:reloadPlugin()
    local had_list = self.list ~= nil
    local filter = self.filter
    local reopen_chat = self.view and self.view.id
    self:stopChatPoll()
    local viewer = self.viewer
    self.viewer, self.view, self.earlier = nil, nil, nil
    if viewer then UIManager:close(viewer) end -- UIManager:close doesn't run close callbacks
    self:closeList()

    local saved = {}
    for _i, name in ipairs(MODULES) do
        saved[name] = package.loaded[name]
        package.loaded[name] = nil
    end
    local ok, new = pcall(dofile, self.path .. "/main.lua")
    if ok and type(new) == "table" then
        local class = getmetatable(self)
        for k, v in pairs(new) do
            if k ~= "__index" then class[k] = v end
        end
        if self:emojiPictures() then self:setupEmojiFont() end
        self:makeApi()
        logger.info("beeper: plugin reloaded")
    else
        for name, mod in pairs(saved) do package.loaded[name] = mod end
        logger.err("beeper: reload failed", new)
    end

    UIManager:nextTick(function()
        if had_list then self:showList(filter) end
        if reopen_chat then self:openChat(reopen_chat) end
        if ok and type(new) == "table" then
            notify(_("KOBeeper reloaded."), 2)
        else
            notify(T(_("Couldn't reload KOBeeper; still running the old version.\n%1"), tostring(new)), 10)
        end
    end)
end

-- ---------------------------------------------------------------------------
-- updating: a newer release updates the bridge (it tests, updates and restarts itself),
-- then the plugin updates from the bridge's copy, so the two always match.
-- (Ported from T3 KOde.)

local function versionParts(v)
    local a, b, c = tostring(v or ""):match("^v?(%d+)%.(%d+)%.(%d+)$")
    if a then return { tonumber(a), tonumber(b), tonumber(c) } end
end

--- True when version a is newer than version b.
local function isNewer(a, b)
    local x, y = versionParts(a), versionParts(b)
    if not x or not y then return false end
    for i = 1, 3 do
        if x[i] ~= y[i] then return x[i] > y[i] end
    end
    return false
end

--- Delete a folder this plugin made next to itself (only those: see Beeper:updatePlugin).
local function removeTree(path)
    if not (path:match("%.koplugin%.new$") or path:match("%.koplugin%.old$")) then return end
    local function remove(p)
        local mode = lfs.attributes(p, "mode")
        if mode == "directory" then
            for name in lfs.dir(p) do
                if name ~= "." and name ~= ".." then remove(p .. "/" .. name) end
            end
            lfs.rmdir(p)
        elseif mode then
            os.remove(p)
        end
    end
    remove(path)
end

function Beeper:pluginVersion()
    local ok, meta = pcall(dofile, self.path .. "/_meta.lua")
    return ok and type(meta) == "table" and meta.version or nil
end

--- The list's top row for an update, or nil when there's nothing to say.
function Beeper:updateRow(up)
    local status = str(up.status)
    if status == "updating" or status == "restarting" then
        return { text = _("Updating KOBeeper…"), bold = true }
    elseif status == "failed" then
        return { text = "! " .. _("The update didn't work. Tap for why."), bold = true, callback = function()
            local why = T(_("Nothing was changed: %1."), str(up.message) or _("no reason given"))
            if str(up.release) and up.self_update == true then
                UIManager:show(ConfirmBox:new{
                    text = why, ok_text = _("Try again"),
                    ok_callback = function() self:updateBridge(up.release) end,
                })
            else
                notify(why, 20)
            end
        end }
    elseif str(up.release) then
        return { text = "↑  " .. T(_("KOBeeper %1 is available"), up.release), bold = true, callback = function()
            self:confirmUpdate(up)
        end }
    elseif isNewer(up.plugin, self:pluginVersion()) then
        return { text = "↑  " .. T(_("Update KOBeeper on this e-reader to %1"), up.plugin), bold = true, callback = function()
            self:updatePlugin()
        end }
    end
end

function Beeper:confirmUpdate(up)
    if up.self_update ~= true then
        notify(str(up.manual) or _("Update the bridge on the computer running it: git pull, then restart it."), 20)
        return
    end
    UIManager:show(ConfirmBox:new{
        text = T(_("Update KOBeeper to %1?\n\nThe bridge tests the new version, updates and restarts. Then KOBeeper on this e-reader updates too. It takes a minute or two."), up.release),
        ok_text = _("Update"),
        ok_callback = function() self:updateBridge(up.release) end,
    })
end

function Beeper:updateBridge(release)
    local ok, err = withBusy(_("Starting the update…"), function()
        return self.api:request("POST", "/v1/update", nil, { action = "update" })
    end)
    if not ok then
        notify(T(_("Couldn't start the update: %1"), err), 10)
        return
    end
    local msg = InfoMessage:new{
        text = T(_("Updating KOBeeper to %1…\nThe bridge tests the new version first, then restarts."), release),
        dismissable = false,
    }
    UIManager:show(msg)
    local deadline = os.time() + 15 * 60
    local function poll()
        -- While the bridge restarts, requests fail; keep asking.
        local got, info = self.api:request("GET", "/v1/update", nil, nil, { 4, 8 })
        if got and str(info.status) == "failed" then
            UIManager:close(msg)
            notify(T(_("The update didn't work. Nothing was changed: %1."), str(info.message) or _("no reason given")), 20)
            pcall(function() self:refreshList(true) end)
        elseif got and info.bridge == release then
            UIManager:close(msg)
            self:updatePlugin()
        elseif os.time() > deadline then
            UIManager:close(msg)
            notify(_("The bridge hasn't come back after updating. Check it on the computer running it."), 20)
        else
            UIManager:scheduleIn(3, poll)
        end
    end
    UIManager:scheduleIn(3, poll)
end

--- Download the bridge's copy of the plugin next to this one, check every file, then
--- swap the folders and reload. Any failure leaves the running plugin as it was.
function Beeper:updatePlugin()
    local sha2 = require("ffi/sha2")
    local new_dir, old_dir = self.path .. ".new", self.path .. ".old"
    local ok, err = withBusy(_("Updating KOBeeper on this e-reader…"), function()
        local got, manifest = self.api:request("GET", "/v1/plugin")
        if not got then return false, manifest end
        if type(manifest.files) ~= "table" or #manifest.files == 0 then
            return false, _("The bridge sent no plugin files.")
        end
        removeTree(new_dir)
        if not lfs.mkdir(new_dir) then return false, T(_("Can't write %1"), new_dir) end
        for _i, f in ipairs(manifest.files) do
            local name = str(f.path)
            if not name or not name:match("^[%w%._%-]+$") or name:sub(1, 1) == "." then
                return false, _("The bridge sent an odd file name.")
            end
            local target = new_dir .. "/" .. name
            local done, derr = self.api:download("/v1/plugin/files/" .. name, nil, target)
            if not done then return false, derr end
            local fh = io.open(target, "rb")
            local data = fh and fh:read("*a")
            if fh then fh:close() end
            if not data or #data ~= tonumber(f.size) or sha2.sha256(data) ~= f.sha256 then
                return false, T(_("%1 didn't arrive intact."), name)
            end
        end
        removeTree(old_dir)
        local moved, merr = os.rename(self.path, old_dir)
        if not moved then return false, merr end
        local placed, perr = os.rename(new_dir, self.path)
        if not placed then
            os.rename(old_dir, self.path)
            return false, perr
        end
        removeTree(old_dir)
        return true
    end)
    if not ok then
        removeTree(new_dir)
        notify(T(_("Couldn't update KOBeeper on this e-reader, so it's unchanged: %1"), tostring(err)), 15)
        return
    end
    logger.info("beeper: plugin updated to", self:pluginVersion())
    self:reloadPlugin()
end

function Beeper:onCloseWidget()
    self:stopChatPoll()
    if self.ring_poll then UIManager:unschedule(self.ring_poll) end
    if self.list_poll then UIManager:unschedule(self.list_poll) end
end

return Beeper
