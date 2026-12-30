-- Traffic Driver Styles: lanes (the pure part). The road graph's edge has a lanes string, one character a lane from
-- left to right looking from its inNode to its outNode: '+' a lane that way, '-' one the other way.
--
-- Two lanes or more the car's way: calm and normal drivers keep to the outer one (right in right-hand traffic),
-- reckless ones to the inner one, and pass a slower car in it on the other side. One lane each way: a reckless driver
-- held behind a slow car passes it on the oncoming lane, only when the road is straight and the oncoming lane clear
-- for the whole pass with room to spare (BeamNG's traffic AI never does: its lane choice never picks an oncoming
-- lane and ai.laneChange stops at the lanes going its way).
local L = {}

L.LANE_TOL_M = 0.6        -- a vehicle is "in" a lane within half its width and this
L.CLEAR_BACK_M = 20       -- a lane is clear for a move this far behind (more for a car closing fast) ...
L.CLEAR_AHEAD_M = 40      -- ... to this far ahead
L.JUNCTION_M = 100        -- no lane keeping this close to a junction ahead (the AI's own moves for its turn)
L.KEEP_COOLDOWN_S = 6
L.MIN_MS = 8              -- no lane moves slower than this

-- passing a slower car
L.HELD_GAP_M = 45         -- a car ahead in the lane this close ...
L.HELD_SLOWER_MS = 3      -- ... this much slower than the passer wants to go ...
L.HELD_S = 2.0            -- ... for this long: held
-- A reckless driver with a lane beside it does not wait to be held: it passes from as far as EARLY_M, once it would be up
-- with the slower one within EARLY_S, and close behind one after RECKLESS_HELD_S. (45 m and 2 s, as the others: a 464 hp
-- ETK at 129 km/h came up on a car at 91-105 for 10 s and thought of passing only when already braking behind it, then
-- sat there, the lane beside it free; behind a slower car the lane beside was free 58 % of the time, in the log of
-- 2026-12-28.)
L.RECKLESS_HELD_S = 0.5
L.EARLY_M = 130
L.EARLY_S = 10
L.EARLY_CLOSING_MS = 3
L.EARLY_PAST_M = 30       -- the lane beside counts as better when nobody slow is in it to this far past the slower one
-- (the passer goes this much faster than the car passed, at most PASS_MAX_MS; 8 until 2026-12-01: two cars in a queue at
-- 60-70 km/h were "too long" to pass every time, a reckless ETK held behind them for minutes)
L.PASS_OVER_MS = 11
L.PASS_MAX_MS = 45
L.PASS_MARGIN_M = 25      -- back in this far ahead of it
L.PASS_MAX_S = 9          -- a pass taking longer is not started
L.ONCOMING_MS = 25        -- an unseen oncoming car is assumed at this speed (or the limit, if more)
L.ROOM_M = 60             -- room to spare on the oncoming lane
L.STRAIGHT_DEG = 10       -- the road turns at most this much over the whole pass
L.ABORT_S = 3.5           -- an oncoming car this many seconds away (closing speeds) and the pass not done: back in
L.PAST_M = 12             -- the pass is done this far ahead of the car passed
-- An aborted pass falls back behind the queue's first car only while still level with it: one already MERGE_M ahead of
-- the queue's last car goes back in ahead of it, without braking (it fell back behind the first car from 9 m ahead of
-- the last one, the player: in front of him, braking to 52 km/h, and he ran into it, in game 2026-12-01 02:22); one past
-- the first car but not the last one falls back behind the last one (the queue's cars are under PLATOON_GAP_M apart).
L.MERGE_M = 8
-- Pure: the speed cap of an aborted pass (nil: back in ahead, no cap). firstAhead / lastAhead: the queue's first / last
-- car's distance ahead of the passer (m, negative: behind it), their speeds (m/s).
function L.abortCap(firstAhead, firstV, lastAhead, lastV)
  if lastAhead and lastAhead < -L.MERGE_M then return nil end
  if firstAhead and firstAhead < -L.MERGE_M and lastV then return math.max(3, lastV - 3) end
  if firstV then return math.max(3, firstV - 3) end
  if lastV then return math.max(3, lastV - 3) end
  return nil
end
-- Lanes a road's graph edge does not list (BeamNG.Earth leaves some out: every pass refused there, "no lanes on the road",
-- in game 2026-12-01): a two-way road GUESS_TWO_WAY_M wide or more is one lane each way (GUESS_FOUR_M: two), a one-way
-- road a lane each GUESS_LANE_M (1 to 4). Pure: the lanes string (in -> out) | nil.
L.GUESS_TWO_WAY_M = 5.5
L.GUESS_FOUR_M = 12
L.GUESS_LANE_M = 3.5
-- (leftHand: traffic on the left, its own lanes on the left of the centre line; a two-way road guessed as in
-- right-hand traffic put a car in the UK or Japan in the oncoming lane by the mod's reckoning, so its lane moves and
-- passes went the wrong way)
function L.guessLanes(oneWay, radius, leftHand)
  local w = 2 * (tonumber(radius) or 0)
  if w <= 0 then return nil end
  if oneWay then
    local n = math.max(1, math.min(4, math.floor(w / L.GUESS_LANE_M + 0.5)))
    return string.rep('+', n)
  end
  if w >= L.GUESS_FOUR_M then return leftHand and '++--' or '--++' end
  if w >= L.GUESS_TWO_WAY_M then return leftHand and '+-' or '-+' end
  return nil
end
L.PASS_GIVE_UP_S = 14
-- One lane each way: a car ahead counts as dawdling up to NOT_SLOW_SHARE of the limit (+2 m/s); at the limit +2 m/s
-- only, a normal driver at 78 km/h on a 70 road kept a reckless Phaeton behind it for 3 minutes (in game 2026-12-01).
L.NOT_SLOW_SHARE = 1.25
-- Normal drivers pass on the oncoming lane too, more carefully than the reckless ones (the user, 2026-12-01: braked in
-- front of a normal driver, it only followed): a car under the limit and under NORMAL_ONC_SHARE of what it wants, for
-- NORMAL_ONC_HELD_S; NORMAL_PASS_OVER_MS faster than it; NORMAL_ROOM_M to spare on the oncoming lane. Calm ones do not.
L.NORMAL_ONC_SHARE = 0.9       -- (0.8 the first day; the user, 2026-12-01: "more")
L.NORMAL_ONC_HELD_S = 5
L.NORMAL_PASS_OVER_MS = 8
L.NORMAL_ROOM_M = 120
-- A weak car passes slower and takes longer to speed up (a 136 hp, 1.7 t Wendover set out to pass a car at 87 km/h
-- planned at +40 km/h, stayed alongside 8.6 s and was given up as stuck; four passes before that were aborted for an
-- oncoming car, in game 2026-12-01 03:19): its margin over the car passed is its power per tonne / POWER_OVER_DIV
-- (POWER_OVER_MIN_MS .. its style's own), its speeding up power per tonne / POWER_ACCEL_DIV (1 .. 3.5 m/s2).
L.POWER_OVER_DIV = 12
L.POWER_OVER_MIN_MS = 4
L.POWER_ACCEL_DIV = 35
-- Pure: the margin (m/s) and speeding up (m/s2) of a car of hp and kg passing, its style's margin styleOver.
function L.passPower(hp, kg, styleOver)
  hp, kg = tonumber(hp), tonumber(kg)
  if not hp or not kg or hp <= 0 or kg <= 0 then return styleOver, nil end
  local pt = hp / (kg / 1000)
  local over = math.max(L.POWER_OVER_MIN_MS, math.min(styleOver, pt / L.POWER_OVER_DIV))
  local accel = math.max(1, math.min(3.5, pt / L.POWER_ACCEL_DIV))
  return over, accel
end
-- Aborted passes in a row: the next try ABORT_BACKOFF_S later, doubled each time (ABORT_BACKOFF_MAX_S at most); a pass
-- that got past starts it again.
L.ABORT_BACKOFF_S = 10
L.ABORT_BACKOFF_MAX_S = 120
function L.abortBackoff(n) return math.min(L.ABORT_BACKOFF_MAX_S, L.ABORT_BACKOFF_S * 2 ^ math.max(0, (n or 1) - 1)) end
-- A pass given up (stuck, too long) beside the car it meant to pass: the passer stays out, slowed (the car passed - 3
-- m/s), until that car is YIELD_M ahead of it (or YIELD_MAX_S, or an oncoming car), and only then goes back in: going back
-- in at once it drove into that car's side, 1-5 m beside it (in game 2026-12-01 03:19).
L.YIELD_M = 8
L.YIELD_MAX_S = 6
-- No pass while a car going this way is on the oncoming lane already (passing too): from BUSY_BACK_M behind (more for
-- one closing fast, BUSY_CLOSE_S of its closing) to BUSY_AHEAD_M ahead. A normal Wendover pulled out to pass while a
-- reckless Phaeton passing it was alongside on that lane; both aborted, the Phaeton cut in front of it and they hit
-- (in game 2026-12-01 03:14).
L.BUSY_BACK_M = 40
L.BUSY_AHEAD_M = 60
L.BUSY_CLOSE_S = 4
-- Pure: a car going this way (v > 2 m/s) in lane `lane` within that window? -> it | nil
function L.passLaneBusy(f, others, lane, myV)
  local c = L.center(f, lane)
  for _, o in ipairs(others) do
    if (o.v or 0) > 2 and math.abs(o.lat - c) < f.w * 0.5 + L.LANE_TOL_M then
      local back = L.BUSY_BACK_M + math.max(0, (o.v or 0) - (myV or 0)) * L.BUSY_CLOSE_S
      if o.ahead > -back and o.ahead < L.BUSY_AHEAD_M then return o end
    end
  end
  return nil
end
-- During a pass a capped driver (normal) may go PASS_CAP_OVER_MS faster than the car passed, PASS_CAP_SHARE of the limit
-- at most (its own cap held it to the limit + a few km/h: "they should pass, not crawl", the user, 2026-12-01).
L.PASS_CAP_OVER_MS = 12
L.PASS_CAP_SHARE = 1.3
-- Pure: the cap of a capped driver passing a car doing leadV (m/s), its own cap, the road's limit.
function L.passCap(ownCap, leadV, limit)
  if not ownCap or not leadV or not limit then return ownCap end
  return math.max(ownCap, math.min(leadV + L.PASS_CAP_OVER_MS, limit * L.PASS_CAP_SHARE))
end
-- Back in after a pass (past it, given up, stuck): a lane change over RETURN_S of driving (RETURN_MIN_M at least), its
-- own lane kept on only once there; an ai.reset at once swung it back in a few metres ("they all go back in very
-- sharply", the user, 2026-12-01). An abort (oncoming car near) still goes back at once.
L.RETURN_S = 4
L.RETURN_MIN_M = 60
function L.returnDist(v) return math.max(L.RETURN_MIN_M, (tonumber(v) or 0) * L.RETURN_S) end
L.PASS_COOLDOWN_S = 10
-- (two lanes its way or more: a lane move is a smaller thing than a pass on the oncoming lane; after one, the next in
-- 5 s: with 10 s a car moved into the inner lane could do nothing when a slower one was put right in front of it there)
L.MULTI_PASS_COOLDOWN_S = 5
-- Pure: the outer lane j free enough to pass on: no car there within OUTER_LOOK_M ahead slower than OUTER_FASTER_MS more
-- than lead (the one holding it up) does.
L.OUTER_LOOK_M = 120
L.OUTER_FASTER_MS = 2
function L.outerFree(f, others, j, lead)
  local lo = L.leadIn(f, others, j, L.OUTER_LOOK_M)
  return not lo or lo.v >= ((lead and lead.v) or 0) + L.OUTER_FASTER_MS
end
-- Pure: the slower car a reckless one doing myV, wanting want, is coming up on in lane i -> it, gap | nil
function L.earlyLead(f, others, i, myV, want)
  local lead, gap = L.leadIn(f, others, i, L.EARLY_M)
  if not lead then return nil end
  local closing = (myV or 0) - (lead.v or 0)
  if closing < L.EARLY_CLOSING_MS or lead.v >= (want or 0) - L.HELD_SLOWER_MS or gap > closing * L.EARLY_S then return nil end
  return lead, gap
end
-- Pure: lane j worth moving into from that far back: nobody in it up to EARLY_PAST_M past lead, or that one fast enough to
-- save at least half of the speed lost behind lead.
function L.earlyFree(f, others, j, lead, gap, myV)
  local lo = L.leadIn(f, others, j, gap + L.EARLY_PAST_M)
  return not lo or (lo.v or 0) >= lead.v + math.max(L.OUTER_FASTER_MS, ((myV or 0) - lead.v) * 0.5)
end
-- Pure: others with the road's own bend taken out of their lat: path { { ahead, lat }, ... }, the road's centre line ahead
-- in the car's frame (the frame is straight: 100 m on, a bend of 4 degrees is a whole lane). The ones past the path's end
-- are left out. -> others, how far ahead the path goes
function L.unbend(others, path)
  local far = path[#path] and path[#path][1] or 0
  local out = {}
  for _, o in ipairs(others) do
    if o.ahead <= (path[1] and path[1][1] or 0) then out[#out + 1] = o
    elseif o.ahead <= far then
      for k = 2, #path do
        local a, b = path[k - 1], path[k]
        if o.ahead <= b[1] then
          local c = {}
          for key, val in pairs(o) do c[key] = val end
          c.lat = o.lat - (a[2] + (b[2] - a[2]) * (o.ahead - a[1]) / math.max(0.01, b[1] - a[1]))
          out[#out + 1] = c
          break
        end
      end
    end
  end
  return out, far
end
L.PASS_CLEAR_BACK_M = 30   -- a multi-lane pass: the lane moved into clear this far behind (more when closing) ...
L.PASS_CLEAR_AHEAD_M = 50  -- ... to this far ahead
-- A reckless driver cuts in closer: RECKLESS_CLEAR_BACK_M behind it (more when the one there is faster, as laneClear
-- counts). A DC5 at 120 km/h, held in the right lane by a queue, could not move out for the car it had just gone past
-- on the right at 105 km/h, 8-20 m behind it in the left lane, and sat behind the queue (in game 2026-12-02).
L.RECKLESS_CLEAR_BACK_M = 12
function L.passBack(style) return style == 'reckless' and L.RECKLESS_CLEAR_BACK_M or L.PASS_CLEAR_BACK_M end
-- Keeping to the style's lane: one lane at a time (ai.laneChange), when that lane is clear, no junction near; looked
-- at again CHECK_S later: not in it then (the move had no effect), not tried again for NO_EFFECT_S (and the road's
-- geometry logged); in it and gone back later, moved again KEEP_AGAIN_S after the last move at the soonest.
-- Side by side: a car in the next lane its way within ABREAST_M along, at speeds within ABREAST_DV, for ABREAST_S:
-- the one in the outer lane eases off by ABREAST_KMH, the one in the inner lane speeds up by as much, for
-- ABREAST_HOLD_S (the user, 2026-11-29: "less of traffic going the same speed in both lanes").
L.ABREAST_M = 12
L.ABREAST_DV = 2
L.ABREAST_S = 4
L.ABREAST_KMH = 7
L.ABREAST_HOLD_S = 8

-- Pure: a car alongside in the next lane at nearly the same speed? -> the other | nil
function L.abreastOf(f, others, myV)
  for _, o in ipairs(others) do
    if o.parked then goto continue end   -- (parked: only the oncoming-lane checks count them)
    local dl = math.abs(o.lat - f.lat)
    if math.abs(o.ahead) < L.ABREAST_M and dl > f.w * 0.6 and dl < f.w * 1.6 and math.abs((o.v or 0) - (myV or 0)) < L.ABREAST_DV
        and (o.v or 0) > 3 then
      return o
    end
    ::continue::
  end
  return nil
end

-- No lane move (keeping or passing) in a bend: the road turns at most MOVE_STRAIGHT_DEG over MOVE_LOOK_S at the car's
-- speed (MOVE_LOOK_MIN_M at least) ahead; a move takes MOVE_S at its speed (MOVE_MIN_M at least). A reckless car moved
-- right at 112 km/h in a right-hand bend swung, ran off the road and stood wrecked across it (in game 2026-11-29 11:00).
L.MOVE_STRAIGHT_DEG = 8
L.MOVE_LOOK_S = 4
L.MOVE_LOOK_MIN_M = 150
L.MOVE_S = 4
L.RELOAD_FIX_S = 0.3          -- (a move cut by a road graph rebuild: the rest sent again this long after it)
L.MOVE_MIN_M = 60
-- No lane moves for SETTLE_S after a car is (re)spawned, nor while its speed changes by more than STEADY_MS from one
-- look to the next: a car moved 0.5 s after its respawn, at 8.5 m/s, was launched to 26 m/s by BeamNG.Earth in the
-- middle of it, swerved 4.7 m right, was pulled back left and spun across the road (in game 2026-11-29 12:46).
L.SETTLE_S = 6
L.STEADY_MS = 2
L.STEADY_BRAKE_MS = 3.5
-- Pure: steady enough for a lane move (v now, last the look before, a second ago): speeding up by STEADY_MS at most
-- (a launch), slowing by STEADY_BRAKE_MS at most (braking behind a slower car is when a move out is wanted).
function L.steady(v, last)
  v, last = tonumber(v) or 0, tonumber(last) or 0
  return v - last <= L.STEADY_MS and last - v <= L.STEADY_BRAKE_MS
end

-- Pure: how far ahead a lane move needs the road straight, at speed v (m/s).
function L.moveLook(v) return math.max(L.MOVE_LOOK_MIN_M, (tonumber(v) or 0) * L.MOVE_LOOK_S) end
-- Pure: over how many metres a lane move is made, at speed v.
function L.moveDist(v) return math.max(L.MOVE_MIN_M, (tonumber(v) or 0) * L.MOVE_S) end

-- Turn signals for the mod's own lane moves (ai.laneChange gives none; the AI signals only its own turns at junctions).
-- On toward the lane moved to, SIGNAL_LEAD_S before the move by style (a calm driver signals a good while first, a reckless
-- one as it goes), off SIGNAL_TAIL_S after the move is over; a shift under SIGNAL_MIN_M (a correction) none. A signalled
-- move no longer possible within SIGNAL_WAIT_S after the lead: the signal off, the move dropped.
L.SIGNAL_MIN_M = 1.0
L.SIGNAL_TAIL_S = 1.0
L.SIGNAL_MAX_S = 8
L.SIGNAL_WAIT_S = 3
L.SIGNAL_LEAD_S = { calm = 2.2, normal = 1.0, reckless = 0.4 }   -- (looked at every half second while signalling)
-- (once signalled, the move is made as soon as it is safe: only the lane itself, the player, the bend ahead and the turn
-- on its route are looked at again, L.goAhead. All the reasons to begin one were asked again at every look, 87 of 382
-- signals in the logs of 23-28 December 2026 went off with no move made.)
L.GO_BACK_M = 24
L.GO_AHEAD_M = 22
-- Pure: may a signalled move into lane i go now?
function L.goAhead(f, others, i, myV, style)
  return L.laneClear(f, others, i, myV, style == 'reckless' and L.RECKLESS_CLEAR_BACK_M or L.GO_BACK_M, L.GO_AHEAD_M) and not L.moveThreat(f, others, i, myV)
    and not L.playerNear(f, others, f.idx, i, myV, true, style)
end
-- Pure: the side to signal for a shift (m, right of the car positive) -> 'left' | 'right' | nil
function L.signalSide(shift)
  shift = tonumber(shift) or 0
  if math.abs(shift) < L.SIGNAL_MIN_M then return nil end
  return shift < 0 and 'left' or 'right'
end
-- Pure: how long the signal stays on for a move begun at speed v (m/s)
function L.signalFor(v)
  v = math.max(1, tonumber(v) or 0)
  return math.min(L.SIGNAL_MAX_S, L.moveDist(v) / v + L.SIGNAL_TAIL_S)
end
-- Pure: how long before a lane move (keeping to its lane or passing) a driver of this style signals
function L.signalLead(style) return L.SIGNAL_LEAD_S[style] or L.SIGNAL_LEAD_S.normal end

-- A car moved to its lane that went back by itself within REVERT_S (its route wants that lane: the AI takes the lane
-- for a turn or a fork well ahead, often on BeamNG.Earth's roads) is left alone REVERT_BACKOFF_S, doubled each time
-- it does so again (at most REVERT_MAX_S): moved right, back left, right again was "changing lanes to and fro instead
-- of taking the free right lane" (the user, 2026-11-29 11:47: one car moved right 7 times in 8 minutes).
L.REVERT_S = 90
L.REVERT_BACKOFF_S = 45
L.REVERT_MAX_S = 240

-- Pure: how long to leave a car alone after its n-th going back (n >= 1).
function L.revertBackoff(n)
  return math.min(L.REVERT_MAX_S, L.REVERT_BACKOFF_S * 2 ^ math.max(0, (n or 1) - 1))
end

-- The turn or exit ahead on the car's own route (the car tells: turnSignals.lua report -> M.onTurnAhead): { side (1 right,
-- -1 left, 0 none), dist, look (how far the route is known), at }. Until 2026-12-28 lane moves did not know of it: a car
-- was moved off the lane it needed for its exit, and the AI took it back ("the lane changes are still weird").
L.TURN_KNOWN_S = 4         -- the last word from the car counts this long
L.TURN_LANE_S = 15         -- in the lane for it from this many seconds before ...
L.TURN_LANE_MIN_M, L.TURN_LANE_MAX_M = 200, 600
L.TURN_STAY_M = 200        -- ... and no move away from it from this much earlier on
L.TURN_LAST_S = 3.5        -- no move for it any later than this before it
-- Pure: -> side, metres to it | 0, metres of route known free of one | nil (not known)
function L.turnNow(turn, clock, v)
  if type(turn) ~= 'table' or clock - (turn.at or -1e9) > L.TURN_KNOWN_S then return nil end
  local gone = (clock - turn.at) * (tonumber(v) or 0)
  if (turn.side or 0) == 0 then return 0, (turn.look or 0) - gone end
  return turn.side, turn.dist - gone
end
-- Pure: from how far before a turn its lane is taken, at v m/s
function L.turnLaneM(v) return math.max(L.TURN_LANE_MIN_M, math.min(L.TURN_LANE_MAX_M, (tonumber(v) or 0) * L.TURN_LANE_S)) end
-- Pure: is a move from lane i to lane j away from the turn side, dist m ahead?
function L.turnBars(i, j, side, dist, v)
  if not side or side == 0 then return false end
  return (j - i) * side < 0 and dist < L.turnLaneM(v) + L.TURN_STAY_M
end
-- Pure: the lane one step nearer the one for that turn, while there is still time | nil
function L.turnStep(f, side, dist, v)
  if not side or side == 0 or #f.mine < 2 then return nil end
  if dist > L.turnLaneM(v) or dist < math.max(40, (tonumber(v) or 0) * L.TURN_LAST_S) then return nil end
  return L.stepTowards(f, f.idx, side > 0 and f.mine[#f.mine] or f.mine[1])
end

-- Back into the lane passed from only with nobody slower to catch up with there within CATCH_S: a reckless one went in
-- front of the car passed and out again behind the next (28 of its passes went back within 15 s). And no move straight
-- back to the lane just left within REVERSE_S.
L.CATCH_S = 12
L.CATCH_MAX_M = 350
L.REVERSE_S = { calm = 12, normal = 10, reckless = 8 }
-- Pure: a slower car in lane i that one going want would be behind within CATCH_S -> it | nil
function L.catchUp(f, others, i, want)
  local c = L.center(f, i)
  for _, o in ipairs(others) do
    if not o.parked and math.abs(o.lat - c) < f.w * 0.5 and o.ahead > 0 and o.ahead < L.CATCH_MAX_M then
      local closing = want - (o.v or 0)
      if closing > 2 and o.ahead < math.max(60, closing * L.CATCH_S) then return o end
    end
  end
  return nil
end
-- Pure: is lane i the one it left just now (last: { from, at })?
function L.justLeft(last, i, clock, style)
  return last ~= nil and last.from == i and clock - last.at < (L.REVERSE_S[style] or L.REVERSE_S.normal)
end

L.KEEP_JUNCTION_M = 400
L.KEEP_CLEAR_AHEAD_M = 60
L.CHECK_S = 4
-- (a move with no effect: the car did not move at all, so a try again sooner is not seen as weaving; 6 of 10 moves
-- had none in the log of 2026-11-29 13:40, and the cars were respawned again within ~20 s)
L.NO_EFFECT_S = 10
L.KEEP_AGAIN_S = 12
-- A move with no effect again and again was a car tugged at every ~15 s (one lane move started, the AI back in its lane
-- soon after: "it twitches in its lane, you cannot tell whether it changes lanes or not", the user, 2026-11-30): the
-- wait doubles each time (NO_EFFECT_S, 20, 40 ...), and after NO_EFFECT_GIVE_UP of them the car is left alone
-- NO_EFFECT_MAX_S.
L.NO_EFFECT_GIVE_UP = 3
L.NO_EFFECT_MAX_S = 240
-- Pure: how long to leave a car alone after its n-th move with no effect in a row (n >= 1).
function L.noEffectWait(n)
  n = n or 1
  if n >= L.NO_EFFECT_GIVE_UP then return L.NO_EFFECT_MAX_S end
  return math.min(L.NO_EFFECT_MAX_S, L.NO_EFFECT_S * 2 ^ (n - 1))
end
-- In a lane: within SETTLED_SHARE of a lane's width of its centre. A car half way over at the look after a move (the
-- AI's plan only part shifted) was left straddling the line (a reckless W126 1.2 m off its lane's centre, in game
-- 2026-11-30 19:30): it gets one more shift to the nearer lane's centre.
L.SETTLED_SHARE = 0.25
-- Pure: how long after a move to look whether it got there (the move's own length at its speed, CHECK_S at least).
function L.checkAfter(v)
  v = math.max(1, tonumber(v) or 0)
  return math.max(L.CHECK_S, L.moveDist(v) / v)
end
-- Pure: where a car is after a move from lane `from` to lane `to`: 'to' (settled in it), 'from' (still or again in its
-- old lane), or 'between' (straddling), and the nearer of the two lanes.
function L.settled(f, from, to)
  local dTo, dFrom = math.abs(f.lat - L.center(f, to)), math.abs(f.lat - L.center(f, from))
  local tol = f.w * L.SETTLED_SHARE
  if dTo <= tol then return 'to', to end
  if dFrom <= tol then return 'from', from end
  return 'between', dTo <= dFrom and to or from
end
-- Calm and normal drivers pass too (BeamNG.Earth's own overtaking, overtake.lua, did this for every traffic car; it is
-- off while this mod keeps the lanes: two systems shifting one car add up, past its lane): held behind one doing less
-- than SLOW_SHARE of the speed it wants, for SLOW_HELD_S (calm drivers CALM_HELD_S).
L.SLOW_SHARE = 0.85
L.SLOW_HELD_S = 4
L.CALM_HELD_S = 6

-- The lane a respawned car is put in on a one-way road of laneCount >= 2 lanes (the game's own pick is at random, half
-- of them landed in the left lane and had to be moved, which worked for 4 in 10: the user, 2026-11-29 13:52 "they do
-- not keep right again"). As keepLane puts the styles: two lanes, the outer one; three or more, calm drivers (drawn by
-- the window's shares) the outer, normal and reckless the next one in.
-- shares: {calm, normal, reckless}; u in [0, 1). -> k, the lane counted from the outer one (0 = outer)
-- (three lanes or more: the style drawn, then its place across the road from where u falls in the style's share,
-- prefs: S.LANE_PREF, as keepLane spreads them)
function L.spawnLane(laneCount, shares, u, keepLeftShare, prefs)
  if not laneCount or laneCount < 2 then return nil end
  local c, n, r = math.max(0, tonumber(shares and shares.calm) or 0), math.max(0, tonumber(shares and shares.normal) or 0),
    math.max(0, tonumber(shares and shares.reckless) or 0)
  local total = c + n + r
  if total <= 0 then c, n, total = 0, 1, 1 end
  local x = u * total
  local left = r * (tonumber(keepLeftShare) or 0)        -- (the reckless ones keeping to the inner lane)
  if x >= total - left then return laneCount - 1 end
  if laneCount == 2 then return 0 end              -- (every other style keeps right on two lanes: keepLane)
  local style, a, b
  if x < c then style, a, b = 'calm', 0, c
  elseif x < c + n then style, a, b = 'normal', c, c + n
  else style, a, b = 'reckless', c + n, total - left end
  local range = prefs and prefs[style]
  if not range then return (style == 'calm') and 0 or 1 end
  local t = b > a and (x - a) / (b - a) or 0.5
  return L.prefLane(laneCount, range[1] + (range[2] - range[1]) * t)
end

-- The lanes to try for a respawned car, its own (k) first, then the nearest others; one with another car within
-- SPAWN_CLEAR_M of the spot is passed over.
L.SPAWN_CLEAR_M = 15
-- ... nor one driving towards the spot that reaches it within SPAWN_CLOSE_S (a Phaeton put back 17 m in front of a
-- Wendover launched to 25 m/s half a second before, in its lane: they hit 1 s later, in game 2026-12-01 14:13).
L.SPAWN_CLOSE_S = 3
-- Pure: is a spot taken by a car along m along the road from it (its lateral offset lat, its speed along the road
-- velAlong, same axis), lanes laneW wide?
function L.spotTaken(along, lat, laneW, velAlong)
  if math.abs(lat) >= laneW * 0.75 then return false end
  if math.abs(along) < L.SPAWN_CLEAR_M then return true end
  local v = tonumber(velAlong) or 0
  local toward = (along < 0 and v > 0) or (along > 0 and v < 0)
  return toward and math.abs(along) < L.SPAWN_CLEAR_M + math.abs(v) * L.SPAWN_CLOSE_S
end
function L.spawnOrder(k, laneCount)
  local out = { k }
  for d = 1, laneCount do
    if k - d >= 0 then out[#out + 1] = k - d end
    if k + d <= laneCount - 1 then out[#out + 1] = k + d end
  end
  return out
end

-- Pure: the game's finalizeSpawnPoint lateral position (-1..1 of the road's half width, along dir x up = right of
-- dir) of lane k from the outer one; roadDir: 1 when the road runs along dir, -1 against it; leftHand: traffic on
-- the left (the outer lane is the left one).
function L.spawnXnorm(laneCount, k, roadDir, leftHand)
  local side = (roadDir or 1) * (leftHand and -1 or 1)
  return side * ((laneCount - 1) * 0.5 - k) * 2 / laneCount
end

-- Pure: the lanes string turned to the car's way of travel (along: in -> out).
function L.orient(lanes, along)
  if type(lanes) ~= 'string' or lanes == '' then return nil end
  if along then return lanes end
  return (lanes:reverse():gsub('[%+%-]', { ['+'] = '-', ['-'] = '+' }))
end

-- Pure: the road's frame for a car lat m right of the edge's centre line on a road of half width r with lanes o
-- (oriented). -> { n, w (lane width), idx (the car's lane, 1 = leftmost), mine = { lane indices its way, left to right },
--    other = count the other way } | nil
function L.frame(o, lat, r)
  if not o or not lat or not r or r <= 0 then return nil end
  local n = #o
  if n < 1 then return nil end
  local w = 2 * r / n
  local idx = math.max(1, math.min(n, math.floor((lat + r) / w) + 1))
  local mine, other = {}, 0
  for i = 1, n do
    if o:sub(i, i) == '+' then mine[#mine + 1] = i else other = other + 1 end
  end
  return { n = n, w = w, r = r, idx = idx, mine = mine, other = other, lat = lat }
end

-- Pure: the centre of lane i (m right of the centre line).
function L.center(f, i) return -f.r + (i - 0.5) * f.w end

-- Pure: the lane a style keeps to, by speed: calm the outer one (right in right-hand traffic), normal the outer one on
-- two lanes and the next one in on three or more, reckless the inner one. leftHand: traffic on the left (BeamNG's
-- rules.rightHandDrive). -> lane index | nil (one lane its way)
-- On three lanes or more each driver has its own place across the road, pref (0 the outer lane .. 1 the inner one,
-- drawn by style: S.LANE_PREF): the slow ones in the outer lanes, the fast ones further in, and the inner lane left
-- to the keep-left reckless ones and to passing (the user, 2026-12-02: "mostly in the two right lanes, the fast ones
-- further left, and so on 4 and 5+ lanes"; before, every normal and reckless driver took the second lane and the lanes
-- in from it stood empty on a four- or five-lane road).
-- Pure: the lane (0 = outer) of a place pref on n lanes.
function L.prefLane(n, pref)
  local k = math.floor((tonumber(pref) or 0) * n)
  return math.max(0, math.min(n - 1, k))
end
function L.keepLane(f, style, leftHand, keepLeft, pref)
  if not f or #f.mine < 2 then return nil end
  local fromOuter = {}                       -- (its lanes from the outer one in)
  for i = #f.mine, 1, -1 do fromOuter[#fromOuter + 1] = f.mine[i] end
  if leftHand then
    fromOuter = {}
    for i = 1, #f.mine do fromOuter[#fromOuter + 1] = f.mine[i] end
  end
  local n = #fromOuter
  if style == 'reckless' and keepLeft then return fromOuter[n] end      -- (S.KEEP_LEFT_SHARE of them: the inner lane)
  if n == 2 then return fromOuter[1] end                                 -- (two lanes: all keep right, move in to pass)
  if pref then return fromOuter[1 + L.prefLane(n, pref)] end
  -- (reckless ones keep to the lane the normal ones do and move in only to pass a slower car: all in the inner lane,
  -- they stood out in the traffic at once, the user 2026-11-30 "they should keep right too when there is no one")
  if (style == 'normal' or style == 'reckless') and n >= 3 then return fromOuter[2] end
  return fromOuter[1]
end

-- Pure: a car coming up fast behind in lane i (closing FAST_BEHIND_MS or more, within FAST_BEHIND_M plus FAST_BEHIND_S
-- of its closing): it is about to move out to pass, into the lane in from this one. No move in then: a reckless one
-- held in the right lane moved left to pass just as the player coming up behind it in that lane at 183 km/h moved left
-- to pass it, and they met (in game 2026-11-30 16:48). -> the other | nil
L.FAST_BEHIND_MS = 4
L.FAST_BEHIND_M = 30
L.FAST_BEHIND_S = 6
function L.fastBehind(f, others, i, myV)
  local c = L.center(f, i)
  for _, o in ipairs(others) do
    if o.parked then goto continue end   -- (parked: only the oncoming-lane checks count them)
    if math.abs(o.lat - c) < f.w * 0.5 + L.LANE_TOL_M and o.ahead < 0 then
      local closing = (o.v or 0) - (myV or 0)
      if closing >= L.FAST_BEHIND_MS and -o.ahead < L.FAST_BEHIND_M + closing * L.FAST_BEHIND_S then return o end
    end
    ::continue::
  end
  return nil
end

-- (any move, out as well as in: a car coming up fast behind passes on whichever side it likes, and the cars kept moving
-- into the lane the player was swinging into to pass them, the user 2026-12-01 "they still pull in under you when you
-- pass them": in the log a keep move to the outer lane with the player 16-35 m behind in the same lane, closing at
-- 5-18 m/s, three times in one evening)

-- Pure: the player in lane i or lane j (or between them), from PLAYER_BACK_M behind (more when closing) to
-- PLAYER_AHEAD_M ahead: no lane move then. The player drives as they like: a lane move near them is a move in their
-- way, whatever their speed now (a reckless one moved in with the player 24 m behind going a little slower, and the
-- player then sped up to pass it, in game 2026-12-01). The player ahead in the car's own lane is no reason: that is
-- the slow one it moves out to pass (the user: "and if they pass me because I drive slowly?"). -> the player | nil
L.PLAYER_BACK_M = 40
L.PLAYER_AHEAD_M = 15
L.PLAYER_S = 4
-- held: the car is stuck behind a slower one and moves out to pass it (or round something on the road). The player
-- following it in its own lane at its speed, in the middle of the lane, is no reason then: a reckless Phaeton sat in the
-- right lane behind a slower car, the left lane empty, the player 30 m behind it at 106 against its 103 km/h, and never
-- went (the user, 2026-12-02 "why does the Phaeton not even try to pass?"). The player gaining on it (PLAYER_HELD_CLOSING_MS)
-- or already off the lane's middle toward the lane it moves into (PLAYER_SWING_SHARE of a lane): still no move. The keep
-- moves too: calm and normal ones in the left lane with the player following stayed there ("more and more calm and normal
-- ones in the left lane for no reason", the user, the same day); the cars the player sees are the ones near the player.
L.PLAYER_HELD_CLOSING_MS = 1.5
L.PLAYER_SWING_SHARE = 0.2
-- (style reckless, moving out to pass: the player right on its tail, within PLAYER_TAIL_M, is no reason up to
-- FAST_BEHIND_MS of closing: 4-10 m behind, going 2-4 m/s faster each time the car ahead braked, the player held an ETK
-- behind a slower one with the lane beside it free, in game 2026-12-28.)
L.PLAYER_TAIL_M = 25
function L.playerNear(f, others, i, j, myV, held, style)
  local lo, hi = L.center(f, i), L.center(f, j or i)
  if lo > hi then lo, hi = hi, lo end
  local tol = f.w * 0.5 + L.LANE_TOL_M
  local own = L.center(f, i)
  local toward = j and L.center(f, j) - own or 0
  for _, o in ipairs(others) do
    local inOwn = math.abs(o.lat - own) < f.w * 0.5
    local aheadInOwn = o.ahead > 0 and inOwn
    local most = style == 'reckless' and -o.ahead <= L.PLAYER_TAIL_M and L.FAST_BEHIND_MS or L.PLAYER_HELD_CLOSING_MS
    local follows = held and o.player and inOwn and o.ahead <= 0 and (o.v or 0) - (myV or 0) < most
      and not ((o.lat - own) * toward > 0 and math.abs(o.lat - own) > f.w * L.PLAYER_SWING_SHARE)
    if o.player and not aheadInOwn and not follows and o.lat > lo - tol and o.lat < hi + tol then
      local closing = math.max(0, (o.v or 0) - (myV or 0))
      local back = L.PLAYER_BACK_M + closing * L.PLAYER_S
      if o.ahead > -back and o.ahead < L.PLAYER_AHEAD_M then return o end
    end
  end
  return nil
end

-- Pure: is lane j in from lane i (towards the passing side: lower numbers in right-hand traffic)?
function L.isInner(i, j, leftHand)
  if leftHand then return j > i end
  return j < i
end

-- Pure: the lane one step from lane i towards lane target among the car's lanes (nil: there already).
function L.stepTowards(f, i, target)
  if not target or i == target then return nil end
  local step = target > i and i + 1 or i - 1
  for _, k in ipairs(f.mine) do if k == step then return step end end
  return nil
end

-- Pure: others { { ahead, lat (m right of the centre line), v (along the car's way, m/s), len } }: is lane i clear
-- from back to ahead m (more behind for one closing fast)? myV: the car's speed.
-- (a car coming up faster behind: room for CLEAR_LOOK_S of its closing speed, the time the move takes and then some;
-- it was 3 s, and cars moved out in front of the player coming up at 200 km/h: the user, 2026-11-29 17:35 "they should
-- look at the lane they move into and not ram me or other traffic")
L.CLEAR_LOOK_S = 5
-- (crawl: the car is crawling round a stopped one, L.stoppedAhead: one ahead in that lane already pulling away, faster
-- by CRAWL_AWAY_MS, needs only CRAWL_AHEAD_M; after BeamNG-Earth-Traffic-and-AutoDrive-Fixes overtake.lua laneClear,
-- CodeWMLandfill, MIT)
L.CRAWL_AWAY_MS = 4
L.CRAWL_AHEAD_M = 18
function L.laneClear(f, others, i, myV, back, ahead, crawl)
  local c = L.center(f, i)
  for _, o in ipairs(others) do
    if o.parked then goto continue end   -- (parked: only the oncoming-lane checks count them)
    if math.abs(o.lat - c) < f.w * 0.5 + L.LANE_TOL_M then
      local room = (back or L.CLEAR_BACK_M) + math.max(0, (o.v or 0) - (myV or 0)) * L.CLEAR_LOOK_S
      local front = ahead or L.CLEAR_AHEAD_M
      if crawl and o.ahead > 0 and (o.v or 0) > (myV or 0) + L.CRAWL_AWAY_MS then front = math.min(front, L.CRAWL_AHEAD_M) end
      if o.ahead > -room and o.ahead < front then return false end
    end
    ::continue::
  end
  return true
end

-- A move under way is looked at every half second: a car in the lane moved into, alongside (THREAT_AHEAD_M ahead to
-- THREAT_BACK_M behind) or coming up behind to within THREAT_S of closing, and the car not yet over: it goes back.
L.THREAT_AHEAD_M = 8
L.THREAT_BACK_M = 6
L.THREAT_S = 2.5
-- Pure: such a car in lane i? -> the other | nil
function L.moveThreat(f, others, i, myV)
  local c = L.center(f, i)
  for _, o in ipairs(others) do
    if o.parked then goto continue end   -- (parked: only the oncoming-lane checks count them)
    if math.abs(o.lat - c) < f.w * 0.5 + L.LANE_TOL_M then
      local closing = math.max(0, (o.v or 0) - (myV or 0))
      if o.ahead < L.THREAT_AHEAD_M and o.ahead > -(L.THREAT_BACK_M + closing * L.THREAT_S) then return o end
    end
    ::continue::
  end
  return nil
end

-- A stopped car ahead (a wreck, a broken-down or stalled one) is gone round at any speed, the car crawling or standing
-- behind it too: the lane-move speed floor (MIN_MS) kept a Mercedes queued behind a Renault that slowed from 14 km/h to
-- a stop (in game 2026-12-05). The one ahead counts as stopped under WRECK_MS with no car within WRECK_QUEUE_M in front
-- of it in its lane (else it is a queue, waiting like the rest); held WRECK_HELD_S behind it, the car moves out, by the
-- same checks as a pass (a straight road, no junction within JUNCTION_M: not round a queue at a light, the side lane
-- clear). After BeamNG-Earth-Traffic-and-AutoDrive-Fixes overtake.lua (WRECK_SPEED_MS, WRECK_HELD_S; CodeWMLandfill,
-- MIT).
L.WRECK_MS = 3.0
L.WRECK_QUEUE_M = 15
L.WRECK_HELD_S = 1.5
-- Pure: is lead (in lane i, from leadIn) a stopped car, not the head of a queue? -> bool
function L.stoppedAhead(f, others, i, lead)
  if type(lead) ~= 'table' or (tonumber(lead.v) or 99) >= L.WRECK_MS then return false end
  local c, front = L.center(f, i), (lead.ahead or 0) + (lead.len or 5)
  for _, o in ipairs(others) do
    if o ~= lead and not (o.id and o.id == lead.id) and not o.parked and math.abs(o.lat - c) < f.w * 0.5 + L.LANE_TOL_M
        and o.ahead > (lead.ahead or 0) and o.ahead <= front + L.WRECK_QUEUE_M then
      return false
    end
  end
  return true
end

-- Pure: the nearest vehicle ahead in lane i within m. -> other, gap | nil
function L.leadIn(f, others, i, m)
  local c, best, gap = L.center(f, i), nil, nil
  for _, o in ipairs(others) do
    if o.parked then goto continue end   -- (parked: only the oncoming-lane checks count them)
    if math.abs(o.lat - c) < f.w * 0.5 and o.ahead > 0 and o.ahead <= m and (not gap or o.ahead < gap) then
      best, gap = o, o.ahead
    end
    ::continue::
  end
  return best, gap
end

-- Pure: a pass of a car gap m ahead doing leadV (length leadLen), the road's limit limit: how long it takes and how
-- far ahead the oncoming lane must be clear. -> seconds, metres | nil (too long)
-- (over, room: a normal driver's own, NORMAL_PASS_OVER_MS and NORMAL_ROOM_M; default the reckless one's. accel: the
-- car's speeding up (m/s2, L.passAccel): the time to gain that speed counted too; nil: none, as before)
function L.passPlan(gap, leadV, leadLen, limit, over, room, accel)
  local passV = math.min(L.PASS_MAX_MS, leadV + (over or L.PASS_OVER_MS))
  local rel = passV - leadV
  if rel < 3 then return nil end
  local dist = gap + (leadLen or 5) + L.PASS_MARGIN_M
  local t = dist / rel
  if accel and accel > 0 then
    local tAcc = rel / accel
    local dAcc = rel * 0.5 * tAcc
    if dist <= dAcc then t = math.sqrt(2 * dist / accel) else t = tAcc + (dist - dAcc) / rel end
  end
  if t > L.PASS_MAX_S then return nil end
  local onc = math.max(L.ONCOMING_MS, tonumber(limit) or 0)
  return t, t * (passV + onc) + (room or L.ROOM_M), passV
end

-- A pass is of the whole queue ahead in the lane (cars less than PLATOON_GAP_M apart), not of its first car only
-- (passing one with another 20 m ahead of it left nowhere to go back in: in game 2026-11-29 11:53); a pass that has
-- not gained STUCK_GAIN_M on its last car within STUCK_S is given up at once (the car sat on the centre line 14 s,
-- six times over), not tried again for STUCK_COOLDOWN_S. The move out is made again every PASS_RESHIFT_S while the car
-- is more than PASS_LAT_TOL_M off the oncoming lane's centre (the AI out of its lane drifts to the road's centre).
L.PLATOON_GAP_M = 35
-- (7 s: 5 until 2026-12-01; right after the pass's ai.reset the AI slows a moment, and a 296 hp Sunburst only 5 m/s
-- faster than the car passed was given up as stuck at 6 s)
L.STUCK_S = 7
L.STUCK_GAIN_M = 3
-- The speed a reckless driver (no cap of its own) wants, for "held": RECKLESS_WANT_SHARE of the limit, the limit +
-- RECKLESS_WANT_OVER_MS at least. (The limit x 1.3 of the others: a normal driver at 83 km/h on a 70 road was not "slow"
-- enough, and a reckless Sunburst followed it a minute without a try, in game 2026-12-01.)
L.RECKLESS_WANT_SHARE = 1.5
L.RECKLESS_WANT_OVER_MS = 8
-- Pushed from behind: a reckless driver with one close behind it in its lane (PUSH_BACK_M, or PUSH_GAP_S at its speed),
-- keeping up with it (no more than PUSH_KEEPUP_MS slower), PUSH_S long, drives harder (aggression + PUSH_AGGR_ADD, at most
-- PUSH_AGGR_MAX) while its lane ahead is free (PUSH_CLEAR_M, or PUSH_CLEAR_S at its speed) and the road straight; on for
-- PUSH_HOLD_S after the last push (the user, 2026-12-02: "if you sit on a reckless one's tail it speeds up, if it can and
-- the lane ahead is clear").
L.PUSH_BACK_M = 18
L.PUSH_GAP_S = 1.0
L.PUSH_KEEPUP_MS = 1
L.PUSH_S = 1.5
L.PUSH_HOLD_S = 6
L.PUSH_AGGR_ADD = 0.2
L.PUSH_AGGR_MAX = 0.92
L.PUSH_CLEAR_M = 80
L.PUSH_CLEAR_S = 3
-- Pure: the one pushing it from behind in lane i (others: as laneClear) -> it | nil
function L.pusher(f, others, i, myV)
  myV = tonumber(myV) or 0
  local c = L.center(f, i)
  local back = math.max(L.PUSH_BACK_M, myV * L.PUSH_GAP_S)
  for _, o in ipairs(others) do
    if not o.parked and math.abs(o.lat - c) < f.w * 0.5 and o.ahead < 0 and -o.ahead <= back
        and (o.v or 0) >= myV - L.PUSH_KEEPUP_MS then
      return o
    end
  end
  return nil
end
-- Pure: lane i free ahead far enough to speed up into
function L.pushRoom(f, others, i, myV)
  return L.leadIn(f, others, i, math.max(L.PUSH_CLEAR_M, (tonumber(myV) or 0) * L.PUSH_CLEAR_S)) == nil
end
-- The player behind a car in its lane sounds the horn or flashes the high beams: the car moves over to the outer lane (the
-- right one in right-hand traffic), any style, when that lane is clear and the road straight; a cue counts YIELD_CUE_S, for
-- a car up to YIELD_BACK_M ahead of the player; it stays there YIELD_STAY_S (the user, 2026-12-02: "make them move to the
-- right lane if you honk or flash at them", "for all of them").
-- (YIELD_CUE_S 3 until the first try in game, 2026-12-02: a simple_traffic car flashed at five times in 25 s yielded only
-- after the last one: the car in the right lane beside the player was 14-35 m behind it at its speed, inside the 30 m
-- a move needs behind. Now the cue lasts 10 s, the car moving over as soon as there is room, and it goes in front of one
-- YIELD_CLEAR_BACK_M behind in that lane, more when that one is faster, as a reckless one cuts in.)
-- (More willing, the user 2026-12-12 "make them get out of the lane more readily": in his drive most flashes were
-- turned down for a bend (over MOVE_STRAIGHT_DEG, 8 deg) or the outer lane busy, which counted any car up to
-- KEEP_CLEAR_AHEAD_M (60 m) ahead in it. A yield now takes a bend up to YIELD_STRAIGHT_DEG and needs the outer lane
-- clear only YIELD_CLEAR_AHEAD_M ahead (it follows a slower car there), and a cue counts YIELD_CUE_S.)
L.YIELD_CUE_S = 15
L.YIELD_BACK_M = 90
L.YIELD_STAY_S = 20
L.YIELD_CLEAR_BACK_M = 8
L.YIELD_CLEAR_AHEAD_M = 20
L.YIELD_STRAIGHT_DEG = 20
L.YIELD_PASS_S = 6            -- held up in the outer lane it may pass again after this
-- Pure: lane i without a slower car it would soon stand on the brakes behind (braked for at YIELD_ROOM_MS2)? A car at
-- 122 km/h let one by into the lane of one at 52, and crawled there: that one is passed first.
L.YIELD_ROOM_MS2 = 1.5
function L.roomAhead(f, others, i, myV)
  for _, o in ipairs(others) do
    local closing = (myV or 0) - (o.v or 0)
    if not o.parked and closing > 0 and o.ahead > 0 and math.abs(o.lat - L.center(f, i)) < f.w * 0.5
        and o.ahead < L.YIELD_CLEAR_AHEAD_M + closing * closing / (2 * L.YIELD_ROOM_MS2) then
      return false
    end
  end
  return true
end
-- Pure: the player behind in lane i (by the lane nearest it, not within a tolerance), going our way, and lane i not the
-- outer lane (the user, 2026-12-12: flashing from the right lane, cars moved over into his lane in front of him; a car
-- yields only to one coming up in the inner lane(s)) -> the player | nil
function L.playerBehindIn(f, others, i, back, leftHand)
  if not L.outerOf(f, i, leftHand) then return nil end
  for _, o in ipairs(others) do
    if o.player and o.ahead < 0 and -o.ahead <= back and (o.v or 0) > L.MIN_MS * 0.5 then
      local k = math.floor((o.lat + f.r) / f.w) + 1
      if k == i then return o end
    end
  end
  return nil
end
-- Pure: the player behind in lane i within back m -> the player | nil
function L.playerBehind(f, others, i, back)
  local c = L.center(f, i)
  for _, o in ipairs(others) do
    if o.player and math.abs(o.lat - c) < f.w * 0.5 + L.LANE_TOL_M and o.ahead < 0 and -o.ahead <= back then return o end
  end
  return nil
end
-- Pure: the lane outside lane i its way (higher number in right-hand traffic) -> lane | nil
function L.outerOf(f, i, leftHand)
  local j = leftHand and i - 1 or i + 1
  for _, k in ipairs(f.mine) do if k == j then return j end end
  return nil
end
-- Pure: the aggression when pushed
function L.pushAggr(aggr) return math.min(L.PUSH_AGGR_MAX, math.max(tonumber(aggr) or 0, (tonumber(aggr) or 0) + L.PUSH_AGGR_ADD)) end

function L.recklessWant(limit)
  limit = tonumber(limit) or 0
  return math.max(limit * L.RECKLESS_WANT_SHARE, limit + L.RECKLESS_WANT_OVER_MS)
end
L.STUCK_COOLDOWN_S = 25
L.PASS_RESHIFT_S = 0.45
L.PASS_LAT_TOL_M = 0.5

-- Pure: the last car of the queue in lane i that starts with lead (others: as laneClear). -> last, its ahead, count
function L.platoon(f, others, i, lead)
  local c = L.center(f, i)
  local inLane = {}
  for _, o in ipairs(others) do
    if o.parked then goto continue end   -- (parked: only the oncoming-lane checks count them)
    if math.abs(o.lat - c) < f.w * 0.5 and o.ahead >= lead.ahead then inLane[#inLane + 1] = o end
    ::continue::
  end
  table.sort(inLane, function(a, b) return a.ahead < b.ahead end)
  local last, n = lead, 1
  for _, o in ipairs(inLane) do
    if o ~= lead and o.id ~= lead.id then
      if o.ahead - last.ahead <= L.PLATOON_GAP_M then last, n = o, n + 1 else break end
    end
  end
  return last, last.ahead, n
end

-- Pure: the oncoming lane clear for need m (others with lat in it, coming or standing)? lane: its index.
function L.oncomingClear(f, others, lane, need)
  local c = L.center(f, lane)
  for _, o in ipairs(others) do
    if math.abs(o.lat - c) < f.w * 0.5 + L.LANE_TOL_M and o.ahead > -10 and o.ahead < need then return false end
  end
  return true
end

-- Pure: back in now? An oncoming vehicle within ABORT_S at closing speed, myV the passer's speed. -> true | false
function L.mustAbort(f, others, lane, myV)
  local c = L.center(f, lane)
  for _, o in ipairs(others) do
    if math.abs(o.lat - c) < f.w * 0.5 + L.LANE_TOL_M and o.ahead > 0 then
      local closing = (myV or 0) - (o.v or 0)            -- (o.v negative for one coming)
      if closing > 0 and o.ahead / closing < L.ABORT_S then return true end
      if o.ahead < 40 then return true end
    end
  end
  return false
end

-- Pure: the oncoming lane to pass in (the one next to the car's lane on the inner side), or nil.
function L.passLane(f, leftHand)
  if not f or #f.mine ~= 1 or f.other < 1 then return nil end
  local my = f.mine[1]
  local lane = leftHand and my + 1 or my - 1
  if lane < 1 or lane > f.n then return nil end
  return lane
end

return L
