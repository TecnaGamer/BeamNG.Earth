-- Traffic Driver Styles: sub-half-metre seams next to junctions taken out of BeamNG.Earth's road graph.
--
-- Earth's graph has a node a few centimetres from many junctions: 104 of them around Moscow (2026-12-04), e.g. 7 cm
-- past the right turn from Konenkova Street onto the three-lane one-way road. Earth's own pass
-- (navgraph.compactShortEdges) only takes out seams between two plain road nodes. The stock AI works out a node's
-- lanes from the direction of the edges on each side of it, and a 7 cm edge points any which way: the lanes there
-- turned, and cars turning onto that road ran off it to the right, crashed and then backed and turned round on the
-- junction. SM.compactJunctionSeams runs right after Earth's pass, on the same double-sided node table, before the
-- graph goes into the game's map.
local SM = {}

SM.SEAM_M = 0.5     -- seams this short or shorter are taken out

local function degree(n)
  local c = 0
  for _ in pairs(n.links) do c = c + 1 end
  return c
end

-- Pure-ish (positions need .x .y .z): nodes {name = {pos, radius, links = {other = edge}}}, every edge in both ends'
-- links, edge.inNode/outNode/inPos/outPos. A node B with two roads whose one road (to A, not a plain road node:
-- a junction or a dead end) is SEAM_M or shorter is taken out: its other road (to Q) goes to A instead. Not when B or
-- A is protected (Earth's clip cuts and signal nodes), A already has a road to Q, or the two roads' one-way flow does
-- not run on through B. Returns how many nodes (= edges) were taken out.
function SM.compactJunctionSeams(nodes, protected, maxM)
  protected = protected or {}
  local max2 = (maxM or SM.SEAM_M) ^ 2
  local ids = {}
  for id in pairs(nodes) do ids[#ids + 1] = id end
  table.sort(ids, function(x, y) return tostring(x) < tostring(y) end)
  local removed = 0
  for _, b in ipairs(ids) do
    local B = nodes[b]
    if B and not protected[b] and degree(B) == 2 then
      local n1 = next(B.links)
      local n2 = next(B.links, n1)
      for _, pair in ipairs({ { n1, n2 }, { n2, n1 } }) do
        local a, q = pair[1], pair[2]
        local A, Q = nodes[a], nodes[q]
        local e, after = B.links[a], B.links[q]
        if A and Q and e and after and not protected[a] and degree(A) ~= 2 and not A.links[q]
            and (A.pos.x - B.pos.x) ^ 2 + (A.pos.y - B.pos.y) ^ 2 + (A.pos.z - B.pos.z) ^ 2 <= max2
            and (e.oneWay == true) == (after.oneWay == true)
            and (not e.oneWay or (e.inNode == a and after.inNode == b) or (e.outNode == a and after.outNode == b)) then
          if after.inNode == b then after.inNode, after.inPos = a, A.pos
          else after.outNode, after.outPos = a, A.pos end
          A.links[b], Q.links[b] = nil, nil
          A.links[q], Q.links[a] = after, after
          nodes[b] = nil
          removed = removed + 1
          break
        end
      end
    end
  end
  return removed
end

return SM
