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

local deviceName = "mvcQlinks"
local intervalMs = 250
local heartbeatMs = 1000

-- MIDI CC that moves the MPC 3 project crossfader (A/B) for the desktop app.
-- Channel is zero-based here (15 = MIDI channel 16); the app sends CC 20 on ch 16.
local XFADER_CH = 15
local XFADER_CC = 20
local lastXfader = nil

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

function mvcQlinks.HandleMIDICC(channel, cc, value)
    if channel == XFADER_CH and cc == XFADER_CC then
        moveXfader(value)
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
end

function mvcQlinks.OnUnload()
    mvcQlinks.timer.Stop()
    pcall(function()
        mvcQlinks.mappings.script.RemoveCCToScript(XFADER_CH, XFADER_CC)
    end)
    print("MVC_QLINK_UNLOADED")
end
