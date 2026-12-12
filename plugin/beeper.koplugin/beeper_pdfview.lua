--[[--
A PDF from a chat, a page at a time: KOReader's image viewer, fed pages that
KOReader's MuPDF draws as they're turned to. Tap the right or left third of the
screen (or swipe) for the next or previous page, pinch or spread to zoom, and the
middle for the buttons. The document stays open until the viewer closes.
--]]

local Blitbuffer = require("ffi/blitbuffer")
local Device = require("device")
local DrawContext = require("ffi/drawcontext")
local ImageViewer = require("ui/widget/imageviewer")
local UIManager = require("ui/uimanager")
local logger = require("logger")

local PdfView = {}

-- Pages are drawn this much larger than fits the screen, so text stays sharp when zoomed.
local SHARPNESS = 1.5

--- Draw page `n` of `doc` to fit `w` x `h`, SHARPNESS times over. A page MuPDF can't draw
--- comes out blank rather than taking the viewer down with it.
local function drawPage(doc, n, w, h)
    local ok, bb = pcall(function()
        local page = doc:openPage(n)
        local dc = DrawContext.new()
        local pw, ph = page:getSize(dc)
        dc:setZoom(SHARPNESS * math.min(w / pw, h / ph))
        local zw, zh = page:getSize(dc)
        local drawn = page:draw_new(dc, math.ceil(zw), math.ceil(zh), 0, 0)
        page:close()
        return drawn
    end)
    if ok and bb then return bb end
    logger.warn("beeper: couldn't draw PDF page", n, bb)
    local blank = Blitbuffer.new(w, h, Blitbuffer.TYPE_BB8)
    blank:fill(Blitbuffer.COLOR_WHITE)
    return blank
end

--- Show the PDF at `path`, titled `title`. Returns true, or false and why not.
function PdfView.show(path, title)
    local mupdf = require("ffi/mupdf")
    local ok, doc = pcall(mupdf.openDocument, path)
    if not ok or not doc then
        logger.warn("beeper: couldn't open PDF", path, doc)
        return false, "unreadable"
    end
    if doc:needsPassword() then
        doc:close()
        return false, "password"
    end
    local count = doc:getPages()
    local w, h = Device.screen:getWidth(), Device.screen:getHeight()
    -- The viewer frees each page's drawing when it turns the page (image_disposable on the
    -- list) and calls the list's free() when it closes (image_disposable on the viewer).
    local pages = { image_disposable = true }
    for n = 1, count do
        pages[n] = function() return drawPage(doc, n, w, h) end
    end
    function pages.free()
        if doc then
            doc:close()
            doc = nil
        end
    end
    UIManager:show(ImageViewer:new{
        image = pages,
        images_list_nb = count,
        image_disposable = true,
        images_keep_pan_and_zoom = false, -- each page starts whole
        fullscreen = true,
        with_title_bar = true,
        title_text = title,
    })
    return true
end

return PdfView
