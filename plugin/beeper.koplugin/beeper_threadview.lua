--[[--
Full-screen chat view: a title bar, the conversation rendered as HTML
(MuPDF, like KOReader's dictionary popups), and a row of buttons.
Forked from T3 KOde's thread view; only the stylesheet differs.

Scrolling is page by page, which suits e-ink: swipe up/down, or tap the
right/left half of the text.
--]]

local Blitbuffer = require("ffi/blitbuffer")
local ButtonTable = require("ui/widget/buttontable")
local Device = require("device")
local FrameContainer = require("ui/widget/container/framecontainer")
local GestureRange = require("ui/gesturerange")
local InputContainer = require("ui/widget/container/inputcontainer")
local ScrollHtmlWidget = require("ui/widget/scrollhtmlwidget")
local Size = require("ui/size")
local TitleBar = require("ui/widget/titlebar")
local UIManager = require("ui/uimanager")
local VerticalGroup = require("ui/widget/verticalgroup")
local Screen = Device.screen

-- MuPDF's CSS parser rejects < and > even inside comments.
local CSS = [[
@page { margin: 0 0 0 0; font-family: 'Noto Sans'; }
body { margin: 0; padding: 0; line-height: 1.3; text-align: left; }
p { margin: 0 0 0.3em 0; }
a { color: black; text-decoration: none; }
.day { text-align: center; font-size: 0.8em; font-weight: bold; color: #444;
       margin: 0.8em 0 0.5em 0; border-top: 1px solid #aaa; padding-top: 0.25em; }
.msg { margin: 0 0 0.7em 0; }
.me { border-left: 4px solid black; padding-left: 0.5em; }
.pending { color: #555; }
.sender { font-weight: bold; font-size: 0.78em; color: #333; margin-bottom: 0.1em; }
.quote { font-size: 0.85em; color: #444; border-left: 2px solid #888; padding-left: 0.4em;
         margin: 0 0 0.25em 0; }
.att { color: #333; font-size: 0.9em; }
.react { font-size: 0.85em; color: #333; }
.img { margin: 0.2em 0 0.3em 0; }
img { max-width: 100%; }
img.sticker { max-width: 35%; }
.note { color: #444; font-style: italic; }
.file { margin: 0.2em 0 0.3em 0; }
.file a { display: block; border: 2px solid black; padding: 0.5em 0.6em; font-weight: bold; }
.fileinfo { font-weight: normal; font-size: 0.8em; color: #444; }
@font-face { font-family: 'KOBeeper Emoji'; src: url('kobeeper-emoji.ttf'); }
.emo { font-family: 'KOBeeper Emoji'; }
.more { text-align: center; margin-bottom: 0.9em; }
.more a { display: block; border: 2px solid black; padding: 0.7em 0.5em; font-weight: bold; }
]]

local ThreadView = InputContainer:extend{
    title = nil,
    html = "",
    buttons = nil, -- ButtonTable rows
    font_size = 20,
    start_at_bottom = true,
    start_page = nil, -- open on this page instead (e.g. to stay put after expanding a turn)
    anchor_uri = nil, -- or on the page with the link to this uri (the start of the agent's reply)
    above_uri = nil, -- or on the page before the one with this link (what's just above it)
    scroll_callback = nil, -- function(at_end) after each page turn
    wide_links = nil, -- { [uri] = true }: links drawn as a box (CSS), tappable across its whole row
    refresh = "full", -- e-ink refresh on show: "full" flashes to clear ghosting, "ui" doesn't
    close_callback = nil,
    title_hold_callback = nil, -- function() for a hold on the title bar
    link_callback = nil, -- function(uri) for taps on links in the HTML
    -- A hold in the HTML goes to link_callback as the nearest link at or above it whose
    -- uri starts with this (each message starts with a link to it), or is ignored.
    hold_link_prefix = nil,
    resource_dir = nil, -- folder that <img src="name"> in the HTML is relative to
    covers_fullscreen = true,
}

function ThreadView:init()
    self.width = Screen:getWidth()
    self.height = Screen:getHeight()
    self.dimen = { x = 0, y = 0, w = self.width, h = self.height }
    local pad = Size.padding.large

    self.titlebar = TitleBar:new{
        width = self.width,
        align = "left",
        with_bottom_line = true,
        title = self.title,
        title_shrink_font_to_fit = true,
        close_callback = function() self:onClose() end,
        show_parent = self,
    }
    self.button_table = ButtonTable:new{
        width = self.width - 2 * Size.padding.default,
        buttons = self.buttons or {},
        zero_sep = true,
        show_parent = self,
    }
    local html_height = self.height - self.titlebar:getHeight() - self.button_table:getSize().h - 2 * pad
    self.html_widget = ScrollHtmlWidget:new{
        html_body = self.html,
        css = CSS,
        default_font_size = Screen:scaleBySize(self.font_size),
        width = self.width - 2 * pad,
        height = html_height,
        dialog = self,
        html_resource_directory = self.resource_dir,
        html_link_tapped_callback = self.link_callback and function(link)
            if type(link) == "table" and type(link.uri) == "string" then self.link_callback(link.uri) end
        end or nil,
    }
    local box = self.html_widget.htmlbox_widget
    self:hookScrolling()
    self:hookWideLinks()
    if not self.start_page and self.anchor_uri then
        self.start_page = self:findLinkPage(self.anchor_uri)
    end
    if not self.start_page and self.above_uri then
        local n = self:findLinkPage(self.above_uri)
        self.start_page = n and math.max(1, n - 1) or 1
    end
    if self.start_page and self.start_page > 1 then
        box:setPageNumber(math.min(self.start_page, box.page_count))
        self.html_widget:_updateScrollBar()
        box:freeBb()
        box:_render()
    elseif self.start_at_bottom and not self.start_page then
        self.html_widget:scrollToRatio(1)
    end

    self[1] = FrameContainer:new{
        background = Blitbuffer.COLOR_WHITE,
        bordersize = 0,
        padding = 0,
        width = self.width,
        height = self.height,
        VerticalGroup:new{
            align = "left",
            self.titlebar,
            FrameContainer:new{
                bordersize = 0,
                padding = pad,
                self.html_widget,
            },
            FrameContainer:new{
                bordersize = 0,
                padding = 0,
                padding_left = Size.padding.default,
                self.button_table,
            },
        },
    }

    if Device:hasKeys() then
        self.key_events = { Close = { { Device.input.group.Back } } }
    end
    self.ges_events = {}
    if self.title_hold_callback then
        -- The title bar's own buttons (close) still get their taps and holds first.
        self.ges_events.HoldTitle = {
            GestureRange:new{ ges = "hold", range = function() return self.titlebar.dimen end },
        }
    end
    if self.hold_link_prefix and self.link_callback then
        self.ges_events.HoldText = {
            GestureRange:new{ ges = "hold", range = function() return self.html_widget.dimen end },
        }
    end
end

--- Tell the owner after each page turn whether it reached the last page.
function ThreadView:hookScrolling()
    local w = self.html_widget
    local box = w.htmlbox_widget
    local scrollText = w.scrollText
    w.scrollText = function(widget, direction)
        scrollText(widget, direction)
        if self.scroll_callback then self.scroll_callback(box.page_number >= box.page_count) end
    end
end

--- MuPDF only makes a link's words tappable. For `wide_links`, a tap anywhere in the
--- row of the box around them counts too: the box's padding is about a line high.
function ThreadView:hookWideLinks()
    if not self.wide_links then return end
    local box = self.html_widget.htmlbox_widget
    local getLinkByPosition = box.getLinkByPosition
    box.getLinkByPosition = function(widget, pos)
        local link = getLinkByPosition(widget, pos)
        if link then return link end
        local page = widget.document:openPage(widget.page_number)
        local links = page:getPageLinks()
        page:close()
        for _i, l in ipairs(links) do
            local pad = l.y1 - l.y0
            if self.wide_links[l.uri] and pos.y >= l.y0 - pad and pos.y < l.y1 + pad then return l end
        end
    end
end

function ThreadView:onHoldTitle()
    self.title_hold_callback()
    return true
end

--- The last link starting with `prefix` on page `n` at or above `y` (nil: anywhere).
local function lastLinkAbove(box, n, prefix, y)
    local page = box.document:openPage(n)
    local links = page:getPageLinks()
    page:close()
    local found, found_y
    for _i, l in ipairs(links) do
        if type(l.uri) == "string" and l.uri:sub(1, #prefix) == prefix and (not y or l.y0 <= y)
                and (not found_y or l.y0 >= found_y) then
            found, found_y = l.uri, l.y0
        end
    end
    return found
end

function ThreadView:onHoldText(_, ges)
    local box = self.html_widget.htmlbox_widget
    local pos = box:getPosFromAbsPos(ges.pos)
    if not pos then return false end
    local uri = lastLinkAbove(box, box.page_number, self.hold_link_prefix, pos.y)
    -- Held near the top of a page: the message may have started on an earlier one.
    local n = box.page_number - 1
    while not uri and n >= 1 do
        uri = lastLinkAbove(box, n, self.hold_link_prefix)
        n = n - 1
    end
    if not uri then return false end
    self.link_callback(uri)
    return true
end

--- The page with a link to `uri`, searching from the end; nil if there is none.
function ThreadView:findLinkPage(uri)
    local box = self.html_widget.htmlbox_widget
    for n = box.page_count, 1, -1 do
        local page = box.document:openPage(n)
        local links = page:getPageLinks()
        page:close()
        for _i, link in ipairs(links) do
            if link.uri == uri then return n end
        end
    end
end

function ThreadView:currentPage()
    return self.html_widget.htmlbox_widget.page_number
end

function ThreadView:atLastPage()
    local box = self.html_widget.htmlbox_widget
    return box.page_number >= box.page_count
end

function ThreadView:onShow()
    -- Opening a thread flashes once to clear ghosting; updates to an open thread don't.
    UIManager:setDirty(self, self.refresh)
    return true
end

function ThreadView:onClose()
    UIManager:close(self)
    if self.close_callback then self.close_callback() end
    return true
end

function ThreadView:onCloseWidget()
    UIManager:setDirty(nil, "ui")
end

return ThreadView
