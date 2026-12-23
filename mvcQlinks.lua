-- mvcQlinks.lua - read-only Q-Link state exporter for MPC Virtual Controller.
--
-- Runs as an MPC controller script (MPC OS 3.11+, Unverified Controller Scripts).
-- It does not map or consume any MIDI. Every 250 ms it reads the 16 Q-Link target
-- names and value strings and prints a JSON line when they change (and once a
-- second as a heartbeat). The desktop app reads those lines from the MPC journal
-- over its existing SSH connection and draws the optional virtual Q-Link panel.

local deviceName = "mvcQlinks"
local intervalMs = 250
local heartbeatMs = 1000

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

function mvcQlinks.HandleMIDICC(channel, cc, value)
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
end

function mvcQlinks.OnUnload()
    mvcQlinks.timer.Stop()
    print("MVC_QLINK_UNLOADED")
end
