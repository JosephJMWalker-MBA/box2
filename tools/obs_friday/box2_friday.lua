--[[
Box2 Friday Night: OBS control script for the temporary Friday production on the Mac.

It never starts or stops streaming or recording, and it never touches the Jetson, the NVR or the camera.
It only switches scenes, plays, pauses and seeks the two segment videos, and shows or hides Newsroom
graphics, inside the "Box2 Friday" scene collection.

Design rule: OBS's own interface never calls into this script during the show. The script registers no
hotkeys and no frontend event callbacks; it only runs a 4-per-second timer. The operator's hotkeys are
OBS's native "show item" hotkeys on small request flags in the scene "OPERATOR · Status (never on air)".
The timer reads a flag, does the request with non-blocking calls, and hides the flag again. (A script
that switches scenes from its timer while also receiving interface callbacks can freeze OBS: the timer
waits for the interface, the interface waits for the script. The offline test reproduced that.)

Rules (see docs/runbooks/FRIDAY_OBS.md):
  * Nothing is scheduled until the operator arms the show (flag "Flag · ARMED" visible). The flag is
    cleared when the script loads, when 0 PRIVACY goes on air and when the settings change.
  * A scheduled change happens only from the scene that is expected before it, inside its window. A manual
    change by the operator is therefore never undone by the schedule.
  * When a segment video ends while its scene is still on air, the next scene follows (armed only).
  * The segment videos play only while their scene is on air (OBS: restart on activate, close when
    inactive), so the Apple TV display, which shows the same sources, shows a video only while it is on air.
  * Going to 0 PRIVACY remembers the video position; going back to that segment resumes it there.
  * Newsroom graphics: one at a time, only while 3 Newsroom is on air, cleared when the Newsroom ends
    (except for 0 PRIVACY).
]]

obs = obslua

local SCENE = {
  standby = "1 Standby", opening = "2 Opening", newsroom = "3 Newsroom", roasts = "4 Yurrmom Roasts",
  picture_this = "5 Picture This", after_hours = "6 After Hours", privacy = "0 PRIVACY",
}
local MEDIA = { [SCENE.roasts] = "Media · Roasts", [SCENE.picture_this] = "Media · Picture This" }
local SHORT = { [SCENE.roasts] = "Roasts", [SCENE.picture_this] = "Picture This" }
local NEXT_AFTER_MEDIA = { [SCENE.roasts] = SCENE.picture_this, [SCENE.picture_this] = SCENE.after_hours }
local NEWS_SCENE = "Prompt · Newsroom"
local NEWS_SLOTS = 8
local OPERATOR_SCENE = "OPERATOR · Status (never on air)"
local FLAG = {
  armed = "Flag · ARMED", next = "Flag · Next prompt", prev = "Flag · Previous prompt", hold = "Flag · Hold",
  clear = "Flag · News clear",
}
local COUNTDOWN_TEXT = "Text · Countdown"
local STATUS_TEXT = "Text · Operator Status"

local cfg = { t_opening = "20:50:00", t_newsroom = "21:00:00", t_roasts = "21:15:00", cue_seconds = 120, window_seconds = 120 }
local steps, schedule_ok = {}, false
local armed = false
local disarm_requested = true  -- the script always starts disarmed
local fired = {}            -- step id -> "fired" | "missed"
local resume_at_ms = {}     -- scene -> position to resume after 0 PRIVACY
local pending_seek = {}     -- scene -> {target, phase, n, tries, ticks}: a resume still being applied
-- OBS seeks to the keyframe at or before the requested time. The weekly videos have a keyframe at every
-- card start and at least every 10 s, so a resume may land up to 10 s early (never late).
local KEYFRAME_SLACK_MS = 11000
local last_scene = nil
local last_pos = {}         -- scene -> last position seen while on air (ms)
local last_state = {}       -- scene -> last media state seen while on air
local ended_seen = {}       -- scene -> true once the end of its video was handled
local played = {}           -- scene -> true once its video was seen playing since the scene went on air
local last_prompt = {}
local shown_news = 0
local text_cache = {}
local last_text_sec = -1

local function log(msg) obs.script_log(obs.LOG_INFO, "Box2: " .. msg) end
local function warn(msg) obs.script_log(obs.LOG_WARNING, "Box2: " .. msg) end

local function parse_hms(s)
  local h, m, sec = string.match(s or "", "^%s*(%d%d?):(%d%d):(%d%d)%s*$")
  h, m, sec = tonumber(h), tonumber(m), tonumber(sec)
  if not h or h > 23 or m > 59 or sec > 59 then return nil end
  return h * 3600 + m * 60 + sec
end

local function rebuild_schedule()
  local a, b, c = parse_hms(cfg.t_opening), parse_hms(cfg.t_newsroom), parse_hms(cfg.t_roasts)
  steps = {}
  schedule_ok = (a ~= nil and b ~= nil and c ~= nil and a < b and b < c and cfg.cue_seconds >= 10
                 and cfg.window_seconds >= 10 and cfg.window_seconds <= 600)
  if not schedule_ok then
    warn("schedule INVALID (times must be HH:MM:SS and increasing); scheduled changes are disabled")
    return
  end
  steps = {
    { id = "opening", at = a, at_text = cfg.t_opening, from = SCENE.standby, to = SCENE.opening },
    { id = "newsroom", at = b, at_text = cfg.t_newsroom, from = SCENE.opening, to = SCENE.newsroom },
    { id = "roasts", at = c, at_text = cfg.t_roasts, from = SCENE.newsroom, to = SCENE.roasts },
  }
end

local function now_secs()
  local t = os.date("*t")
  return t.hour * 3600 + t.min * 60 + t.sec
end

local function fmt_mmss(ms)
  if ms == nil or ms < 0 then return "--:--" end
  local s = math.floor(ms / 1000)
  return string.format("%02d:%02d", math.floor(s / 60), s % 60)
end

local function current_scene_name()
  local src = obs.obs_frontend_get_current_scene()
  if src == nil then return nil end
  local name = obs.obs_source_get_name(src)
  obs.obs_source_release(src)
  return name
end

local function with_source(name, fn)
  local src = obs.obs_get_source_by_name(name)
  if src == nil then return nil end
  local ok, result = pcall(fn, src)
  obs.obs_source_release(src)
  if not ok then warn("error on " .. name .. ": " .. tostring(result)) return nil end
  return result
end

local function with_item(scene_name, source_name, fn)
  return with_source(scene_name, function(src)
    local scene = obs.obs_scene_from_source(src)
    if scene == nil then return nil end
    local item = obs.obs_scene_find_source(scene, source_name)
    if item == nil then return nil end
    return fn(item)
  end)
end

local function item_visible(scene_name, source_name)
  return with_item(scene_name, source_name, function(item) return obs.obs_sceneitem_visible(item) end) == true
end

local function set_item(scene_name, source_name, visible)
  with_item(scene_name, source_name, function(item) obs.obs_sceneitem_set_visible(item, visible) return true end)
end

local function take_flag(name)  -- true once per press: reads the request flag and clears it
  if item_visible(OPERATOR_SCENE, name) then
    set_item(OPERATOR_SCENE, name, false)
    return true
  end
  return false
end

local function switch_to(name, reason)
  local src = obs.obs_get_source_by_name(name)
  if src == nil then warn("cannot switch: scene '" .. name .. "' is missing") return false end
  obs.obs_frontend_set_current_scene(src)
  obs.obs_source_release(src)
  log("switch to '" .. name .. "' (" .. reason .. ")")
  return true
end

local function media_call(scene, fn)
  return with_source(MEDIA[scene], fn)
end

local function media_state(scene) return media_call(scene, function(s) return obs.obs_source_media_get_state(s) end) end
local function media_time(scene) return media_call(scene, function(s) return obs.obs_source_media_get_time(s) end) end
local function media_duration(scene) return media_call(scene, function(s) return obs.obs_source_media_get_duration(s) end) end

-- Newsroom graphics -------------------------------------------------------------------------------

local function news_set(n)  -- n = 0 hides all
  for i = 1, NEWS_SLOTS do set_item(NEWS_SCENE, string.format("News %02d", i), i == n) end
  if n ~= shown_news then
    if n == 0 then log("news: cleared") else log(string.format("news: graphic %02d shown", n)) end
  end
  shown_news = n
end

-- Requests from the operator ----------------------------------------------------------------------

local function handle_requests(cur)
  if take_flag(FLAG.clear) then news_set(0) end
  for i = 1, NEWS_SLOTS do
    if take_flag(string.format("Flag · News %02d", i)) then
      local name = string.format("News %02d", i)
      local w = with_source(name, function(src) return obs.obs_source_get_width(src) end) or 0
      if w < 64 then
        warn(string.format("news %02d ignored: no graphic in this week's set", i))
      elseif cur == SCENE.newsroom then
        news_set(i)
      else
        warn(string.format("news %02d ignored: graphics are shown only while '%s' is on air", i, SCENE.newsroom))
      end
    end
  end
  local seg = (cur ~= nil and MEDIA[cur] ~= nil) and cur or nil
  for _, which in ipairs({ "next", "prev", "hold" }) do
    if take_flag(FLAG[which]) then
      if seg == nil then
        warn(which .. " ignored: no segment video is on air")
      elseif which == "hold" then
        local st = media_state(seg)
        media_call(seg, function(s) obs.obs_source_media_play_pause(s, st == obs.OBS_MEDIA_STATE_PLAYING) end)
        log(SHORT[seg] .. ((st == obs.OBS_MEDIA_STATE_PLAYING) and ": hold (paused)" or ": resumed"))
      else
        local t, d = media_time(seg) or 0, media_duration(seg) or 0
        local cue = cfg.cue_seconds * 1000
        local n = math.floor(t / cue)
        local target
        if which == "next" then
          target = (n + 1) * cue
          if d > 0 and target >= d - 1000 then target = nil warn("next ignored: this is the last prompt") end
        else
          target = (t - n * cue > 5000) and n * cue or math.max(0, (n - 1) * cue)
        end
        if target ~= nil then
          media_call(seg, function(s) obs.obs_source_media_set_time(s, target) end)
          log(string.format("%s: %s to prompt %d", SHORT[seg], which == "next" and "next" or "previous", math.floor(target / cue) + 1))
        end
      end
    end
  end
end

-- Arming ------------------------------------------------------------------------------------------

local function update_arming()
  if disarm_requested then
    disarm_requested = false
    set_item(OPERATOR_SCENE, FLAG.armed, false)
  end
  local want = item_visible(OPERATOR_SCENE, FLAG.armed)
  if want and not armed then
    rebuild_schedule()
    if not schedule_ok then
      set_item(OPERATOR_SCENE, FLAG.armed, false)
      warn("arm refused: schedule invalid")
      return
    end
    fired = {}
    local now = now_secs()
    for _, s in ipairs(steps) do
      if now >= s.at + cfg.window_seconds then fired[s.id] = "missed" end
    end
    armed = true
    log("show ARMED")
  elseif armed and not want then
    armed = false
    log("show DISARMED")
  end
end

local function disarm(reason)
  if armed or item_visible(OPERATOR_SCENE, FLAG.armed) then
    set_item(OPERATOR_SCENE, FLAG.armed, false)
    if armed then log("show DISARMED (" .. reason .. ")") end
    armed = false
  end
end

-- Scene changes (seen by the timer) ---------------------------------------------------------------

local function on_scene_changed(prev, cur)
  if prev ~= nil and MEDIA[prev] ~= nil then
    -- If a resume was still being applied, keep its target rather than the restart position.
    local left_at = (pending_seek[prev] ~= nil and pending_seek[prev].target) or last_pos[prev]
    if cur == SCENE.privacy and left_at ~= nil and left_at > 0 then
      resume_at_ms[prev] = left_at
      log(SHORT[prev] .. ": left for privacy at " .. fmt_mmss(left_at))
    elseif cur ~= SCENE.privacy then
      resume_at_ms[prev] = nil
    end
    last_pos[prev], last_state[prev] = nil, nil
  end
  if prev == SCENE.newsroom and cur ~= SCENE.privacy and shown_news ~= 0 then news_set(0) end
  if cur ~= nil and MEDIA[cur] ~= nil then
    ended_seen[cur], played[cur] = nil, nil
    if resume_at_ms[cur] ~= nil then
      pending_seek[cur] = {target = resume_at_ms[cur], phase = "wait", n = 0, tries = 0, ticks = 0, prev = -1}
      resume_at_ms[cur] = nil
    end
  end
  if cur == SCENE.privacy then disarm("0 PRIVACY on air") end
  log("on air: " .. tostring(cur))
end

-- Text sources ------------------------------------------------------------------------------------

local function set_text(name, text)
  if text_cache[name] == text then return end
  local ok = with_source(name, function(src)
    local s = obs.obs_data_create()
    obs.obs_data_set_string(s, "text", text)
    obs.obs_source_update(src, s)
    obs.obs_data_release(s)
    return true
  end)
  if ok then text_cache[name] = text end
end

local function update_texts(now, cur)
  local start = parse_hms(cfg.t_newsroom)
  if start ~= nil then
    local left = start - now
    if left > 0 and left <= 3600 then
      set_text(COUNTDOWN_TEXT, string.format("Starts in %02d:%02d", math.floor(left / 60), left % 60))
    elseif left > 3600 then
      set_text(COUNTDOWN_TEXT, "Starts at " .. string.sub(cfg.t_newsroom, 1, 5))
    else
      set_text(COUNTDOWN_TEXT, "Starting now")
    end
  end
  local lines = {}
  if not schedule_ok then table.insert(lines, "SCHEDULE INVALID: scheduled changes disabled") end
  table.insert(lines, (armed and "ARMED" or "NOT ARMED") .. "   on air: " .. tostring(cur))
  local nxt = nil
  for _, s in ipairs(steps) do
    if fired[s.id] == "missed" then
      table.insert(lines, "missed " .. s.at_text .. "  " .. s.from .. " -> " .. s.to .. "  (switch by hand)")
    elseif fired[s.id] == nil and nxt == nil then
      nxt = s
    end
  end
  if nxt ~= nil then
    table.insert(lines, string.format("next %s  %s -> %s  (in %s; only from %s)", nxt.at_text, nxt.from, nxt.to,
      fmt_mmss((nxt.at - now) * 1000), nxt.from))
  end
  for scene, _ in pairs(MEDIA) do
    if cur == scene then
      local st = last_state[scene]
      local t, d = last_pos[scene] or 0, media_duration(scene) or 0
      local cue = cfg.cue_seconds * 1000
      table.insert(lines, string.format("%s  %s / %s  prompt %d of %d  %s", SHORT[scene], fmt_mmss(t), fmt_mmss(d),
        math.floor(t / cue) + 1, math.max(1, math.floor((d + cue - 1) / cue)),
        st == obs.OBS_MEDIA_STATE_PAUSED and "HOLD" or (st == obs.OBS_MEDIA_STATE_PLAYING and "playing" or "not playing")))
    end
  end
  table.insert(lines, shown_news == 0 and "news: none" or string.format("news: %02d shown", shown_news))
  set_text(STATUS_TEXT, table.concat(lines, "\n"))
end

-- The timer (4 times a second) --------------------------------------------------------------------

local function tick()
  local cur = current_scene_name()
  if cur ~= last_scene then
    local prev = last_scene
    last_scene = cur
    on_scene_changed(prev, cur)
  end

  update_arming()
  handle_requests(cur)

  for scene, _ in pairs(MEDIA) do
    if cur == scene then
      local st = media_state(scene)
      last_state[scene] = st
      if st == obs.OBS_MEDIA_STATE_PLAYING or st == obs.OBS_MEDIA_STATE_PAUSED then
        last_pos[scene] = media_time(scene)
      end
      if st == obs.OBS_MEDIA_STATE_PLAYING and (last_pos[scene] or 0) > 0 then played[scene] = true end
      -- Resume after 0 PRIVACY. OBS reopens and restarts the video when the scene goes on air, and a seek
      -- made while it is still opening is lost. So: wait until the position has advanced on two ticks in a
      -- row (really playing), seek, then allow 2 s for the seek to land before checking it (3 attempts).
      local sk = pending_seek[scene]
      if sk ~= nil then
        local pos = last_pos[scene] or 0
        sk.ticks = sk.ticks + 1
        local landed = st == obs.OBS_MEDIA_STATE_PLAYING and pos >= sk.target - KEYFRAME_SLACK_MS
          and pos <= sk.target + 5000
        if sk.phase == "wait" then
          if st == obs.OBS_MEDIA_STATE_PLAYING and pos > sk.prev and sk.prev >= 0 then sk.n = sk.n + 1 else sk.n = 0 end
          sk.prev = (st == obs.OBS_MEDIA_STATE_PLAYING) and pos or -1
          if sk.n >= 2 then
            sk.phase, sk.ticks, sk.tries = "verify", 0, 1
            local target = sk.target
            media_call(scene, function(s) obs.obs_source_media_set_time(s, target) end)
          elseif sk.ticks >= 40 then
            warn(SHORT[scene] .. ": video did not start; could not resume at " .. fmt_mmss(sk.target))
            pending_seek[scene] = nil
          end
        elseif sk.ticks >= 2 and landed then
          log(SHORT[scene] .. ": resumed at " .. fmt_mmss(pos) .. " (left at " .. fmt_mmss(sk.target) .. ")")
          pending_seek[scene] = nil
        elseif sk.ticks >= 8 then
          if sk.tries >= 3 then
            warn(SHORT[scene] .. ": could not resume at " .. fmt_mmss(sk.target) .. "; use next/previous")
            pending_seek[scene] = nil
          else
            sk.tries, sk.ticks = sk.tries + 1, 0
            local target = sk.target
            media_call(scene, function(s) obs.obs_source_media_set_time(s, target) end)
          end
        end
      end
      if st == obs.OBS_MEDIA_STATE_PLAYING then
        local n = math.floor((last_pos[scene] or 0) / (cfg.cue_seconds * 1000)) + 1
        if last_prompt[scene] ~= n then
          last_prompt[scene] = n
          log(string.format("%s: prompt %d on air", SHORT[scene], n))
        end
      end
      if st == obs.OBS_MEDIA_STATE_ENDED and played[scene] and not ended_seen[scene] then
        ended_seen[scene] = true
        log(SHORT[scene] .. ": video ended")
        if armed then
          switch_to(NEXT_AFTER_MEDIA[scene], SHORT[scene] .. " ended")
        end
      end
    else
      last_prompt[scene] = nil
      pending_seek[scene] = nil
    end
  end

  local now = now_secs()
  if armed and schedule_ok then
    for _, s in ipairs(steps) do
      if fired[s.id] == nil then
        if now >= s.at and now < s.at + cfg.window_seconds then
          if cur == s.from then
            fired[s.id] = "fired"
            switch_to(s.to, "scheduled " .. s.at_text)
          end
        elseif now >= s.at + cfg.window_seconds then
          fired[s.id] = "missed"
          warn("scheduled change " .. s.at_text .. " missed (on air was '" .. tostring(cur) .. "', expected '" .. s.from .. "')")
        end
      end
    end
  end

  if now ~= last_text_sec then
    last_text_sec = now
    update_texts(now, cur)
  end
end

-- OBS script interface ----------------------------------------------------------------------------

function script_description()
  return "<b>Box2 Friday Night</b>: scheduled scene changes (only after arming, only from the expected scene), " ..
         "segment videos, Newsroom graphics. It never starts or stops streaming. Changing these settings disarms the show."
end

function script_properties()
  local p = obs.obs_properties_create()
  obs.obs_properties_add_text(p, "t_opening", "1 Standby -> 2 Opening at (HH:MM:SS)", obs.OBS_TEXT_DEFAULT)
  obs.obs_properties_add_text(p, "t_newsroom", "2 Opening -> 3 Newsroom at", obs.OBS_TEXT_DEFAULT)
  obs.obs_properties_add_text(p, "t_roasts", "3 Newsroom -> 4 Yurrmom Roasts at", obs.OBS_TEXT_DEFAULT)
  obs.obs_properties_add_int(p, "cue_seconds", "Seconds per prompt in the videos", 10, 600, 1)
  obs.obs_properties_add_int(p, "window_seconds", "Seconds a scheduled change may be late", 10, 600, 1)
  return p
end

function script_defaults(settings)
  obs.obs_data_set_default_string(settings, "t_opening", "20:50:00")
  obs.obs_data_set_default_string(settings, "t_newsroom", "21:00:00")
  obs.obs_data_set_default_string(settings, "t_roasts", "21:15:00")
  obs.obs_data_set_default_int(settings, "cue_seconds", 120)
  obs.obs_data_set_default_int(settings, "window_seconds", 120)
end

function script_update(settings)
  cfg.t_opening = obs.obs_data_get_string(settings, "t_opening")
  cfg.t_newsroom = obs.obs_data_get_string(settings, "t_newsroom")
  cfg.t_roasts = obs.obs_data_get_string(settings, "t_roasts")
  cfg.cue_seconds = obs.obs_data_get_int(settings, "cue_seconds")
  cfg.window_seconds = obs.obs_data_get_int(settings, "window_seconds")
  rebuild_schedule()
  disarm_requested = true  -- applied by the timer
end

function script_load(settings)
  script_update(settings)
  obs.timer_add(tick, 250)
  log("control script loaded (disarmed)")
end

function script_unload()
  obs.timer_remove(tick)
end
