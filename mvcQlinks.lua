-- mvcQlinks.lua - Q-Link state exporter and Project A/B crossfader bridge for MPC Virtual Controller.
--
-- Runs as an MPC controller script (MPC OS 3.11+, Unverified Controller Scripts).
-- Every 250 ms it reads the 16 Q-Link target names and value strings and prints a JSON
-- line when they change (and once a second as a heartbeat). The desktop app reads those
-- lines from the MPC journal over its existing SSH connection and draws the optional
-- virtual Q-Link panel.
--
-- It also maps MIDI CC 20 on channel 16 (from the add-in's MPC Remote Out port, sent by
-- the app through the MCP send_midi tool) to mpc.force.crossfader.Move(value / 127.0),
-- moving the MPC 3 Project Crossfader (A/B, Crossfader 1). 0 = all A, 127 = all B.
-- The Lua API takes the position normalised (0.0-1.0), not 0-127.
--
-- Side-panel Q-Link twisting: CC 40..55 on channel 16 address Q-Links 0..15 (all 16
-- slots, regardless of the selected bank) for Twist; CC 56..71 address the same slots
-- for a Touch gesture (start/end). Value 64 = no move; 64 + delta twists the Q-Link by
-- delta (-63..+63) with qlinks[index].Twist(delta). Each twist prints MVC_QLINK_ONE
-- with the slot's fresh target/value/position so the app's ring follows the real value.

local deviceName = "mvcQlinks"
local intervalMs = 250
local heartbeatMs = 1000

-- MIDI CC that moves the MPC 3 project crossfader (A/B) for the desktop app.
-- Channel is zero-based here (15 = MIDI channel 16); the app sends CC 20 on ch 16.
local XFADER_CH = 15
local XFADER_CC = 20
local lastXfader = nil

-- Side-panel Q-Link twist commands: CC 40..55 on channel 16 address Q-Links 0..15.
-- Value 64 is zero; 64 + delta twists by delta (-63..63).
local QLINK_CC_BASE = 40
local QLINK_CC_COUNT = 16
local QLINK_TOUCH_CC_BASE = 56
local QLINK_CC_CH = 15

local lastBody = nil
local lastPrint = 0
local lastError = nil

local function esc(s)
    s = tostring(s or "")
    s = s:gsub("\\", "\\\\")
    s = s:gsub('"', '\\"')
    s = s:gsub("[\r\n\t]", " ")
    return s
end

local function readState()
    local qs = mpc.controlSurface.qlinks
    local n = qs.GetNumQLinks()
    local parts = {}
    for i = 0, n - 1 do
        local q = qs[i]
        parts[#parts + 1] = string.format(
            '{"index":%d,"target":"%s","value":"%s","position":%d}',
            i, esc(q.TargetName.value), esc(q.ValueString.value), q.GetPosition())
    end
    return string.format('{"num":%d,"qlinks":[%s]}', n, table.concat(parts, ","))
end

local function emit(force)
    local ok, body = pcall(readState)
    if not ok then
        local err = tostring(body)
        if force or err ~= lastError then
            print("MVC_QLINK_ERROR " .. err)
            lastError = err
        end
        return
    end
    lastError = nil
    local now = mvcQlinks.timer.Now()
    if force or body ~= lastBody or now - lastPrint >= heartbeatMs then
        print("MVC_QLINK " .. body)
        lastBody = body
        lastPrint = now
    end
end

function mvcQlinks.HandleMIDINoteOn(channel, note, velocity)
end

function mvcQlinks.HandleMIDINoteOff(channel, note, velocity)
end

local function moveXfader(value)
    value = math.max(0, math.min(127, math.floor(tonumber(value) or 0)))
    local ok, err = pcall(function()
        if mpc.force and mpc.force.crossfader then
            -- Lua API continuous values are normalised: 0.0 (all A) to 1.0 (all B).
            mpc.force.crossfader.Move(value / 127.0)
        else
            error("mpc.force.crossfader is not available")
        end
    end)
    if ok then
        if lastXfader ~= value then
            lastXfader = value
            print("MVC_XFADER " .. tostring(value))
        end
    else
        print("MVC_XFADER_ERROR " .. tostring(err))
    end
end

local function emitOne(idx)
    local ok, line = pcall(function()
        local q = mpc.controlSurface.qlinks[idx]
        return string.format(
            'MVC_QLINK_ONE {"index":%d,"target":"%s","value":"%s","position":%d}',
            idx, esc(q.TargetName.value), esc(q.ValueString.value), q.GetPosition())
    end)
    if ok then
        print(line)
    end
end

local function touchQlink(idx)
    local ok, err = pcall(function()
        local qs = mpc.controlSurface.qlinks
        local n = qs.GetNumQLinks()
        if idx < 0 or idx >= n then
            error("Q-Link index " .. tostring(idx) .. " out of range (num=" .. tostring(n) .. ")")
        end
        local q = qs[idx]
        if type(q.Touch) == "function" then
            q.Touch()
        end
    end)
    if ok then
        print("MVC_QLINK_TOUCH " .. tostring(idx))
    else
        print("MVC_QLINK_TOUCH_ERROR " .. tostring(err))
    end
end

local function twistQlink(idx, delta)
    local ok, err = pcall(function()
        local qs = mpc.controlSurface.qlinks
        local n = qs.GetNumQLinks()
        if idx < 0 or idx >= n then
            error("Q-Link index " .. tostring(idx) .. " out of range (num=" .. tostring(n) .. ")")
        end
        local q = qs[idx]
        if type(q.Twist) ~= "function" then
            error("qlinks[" .. tostring(idx) .. "].Twist is not available")
        end
        q.Twist(delta)
    end)
    if ok then
        print("MVC_QLINK_TWIST " .. tostring(idx) .. " " .. tostring(delta))
        emitOne(idx)
    else
        print("MVC_QLINK_TWIST_ERROR " .. tostring(err))
    end
end

function mvcQlinks.HandleMIDICC(channel, cc, value)
    if channel == XFADER_CH and cc == XFADER_CC then
        moveXfader(value)
    elseif channel == QLINK_CC_CH and cc >= QLINK_CC_BASE
            and cc < QLINK_CC_BASE + QLINK_CC_COUNT then
        local delta = math.floor(tonumber(value) or 64) - 64
        if delta ~= 0 then
            twistQlink(cc - QLINK_CC_BASE, delta)
        end
    elseif channel == QLINK_CC_CH and cc >= QLINK_TOUCH_CC_BASE
            and cc < QLINK_TOUCH_CC_BASE + QLINK_CC_COUNT then
        touchQlink(cc - QLINK_TOUCH_CC_BASE)
    end
end

function mvcQlinks.HandleMIDISysex(sysexChars)
end

function mvcQlinks.HandleTimer()
    emit(false)
end

function mvcQlinks.OnLoad()
    lastBody = nil
    lastPrint = 0
    lastError = nil
    print("MVC_QLINK_LOADED")
    mvcQlinks.timer.Start(intervalMs)
    emit(true)
    lastXfader = nil
    local ok, err = pcall(function()
        mvcQlinks.mappings.script.AddCCToScript(XFADER_CH, XFADER_CC)
    end)
    if ok then
        print("MVC_XFADER_READY")
    else
        print("MVC_XFADER_MAP_ERROR " .. tostring(err))
    end
    local qmapped, qerr = 0, nil
    for i = 0, QLINK_CC_COUNT - 1 do
        for _, base in ipairs({QLINK_CC_BASE, QLINK_TOUCH_CC_BASE}) do
            local ok2, err2 = pcall(function()
                mvcQlinks.mappings.script.AddCCToScript(QLINK_CC_CH, base + i)
            end)
            if ok2 then
                qmapped = qmapped + 1
            else
                qerr = err2
            end
        end
    end
    if qmapped == QLINK_CC_COUNT * 2 then
        print("MVC_QLINK_TWIST_READY base=" .. QLINK_CC_BASE ..
              " touch=" .. QLINK_TOUCH_CC_BASE .. " count=" .. QLINK_CC_COUNT)
    else
        print("MVC_QLINK_TWIST_MAP_ERROR mapped=" .. qmapped .. "/" .. (QLINK_CC_COUNT * 2) ..
              " err=" .. tostring(qerr))
    end
end

function mvcQlinks.OnUnload()
    mvcQlinks.timer.Stop()
    pcall(function()
        mvcQlinks.mappings.script.RemoveCCToScript(XFADER_CH, XFADER_CC)
    end)
    for i = 0, QLINK_CC_COUNT - 1 do
        for _, base in ipairs({QLINK_CC_BASE, QLINK_TOUCH_CC_BASE}) do
            pcall(function()
                mvcQlinks.mappings.script.RemoveCCToScript(QLINK_CC_CH, base + i)
            end)
        end
    end
    print("MVC_QLINK_UNLOADED")
end
