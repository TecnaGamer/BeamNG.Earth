-- Traffic demand is a simulation, not live traffic data. Use Earth's local
-- game clock. A missing clock is neutral, including on a paused loading page.
local M={}
local periods={{0,0.38},{4,0.28},{6,0.62},{7.5,1},{9,1},{11,0.78},
  {14,0.75},{16.5,1},{18.5,1},{21,0.64},{23,0.46},{24,0.38}}
function M.factor(hour)
  if not hour then return 1 end
  local h=hour%24
  for i=2,#periods do
    local a,b=periods[i-1],periods[i]
    if h<=b[1] then return a[2]+(b[2]-a[2])*(h-a[1])/(b[1]-a[1]) end
  end
  return 1
end

-- Weights are preferences, not assertions about local registration data.
function M.weight(key,graph,hour)
  local w=1
  local p=graph.trafficProfile or {}
  local country=(graph.rules or {}).country
  local city=p.band=='city' or (p.roadDensityKmKm2 or 0)>8
  local day=hour and hour>=7 and hour<18
  if key:find('taxi') then w=city and (day and 1.25 or 1.65) or 0.40
  elseif key:find('delivery') then w=day and 1.55 or 0.48
  elseif key:find('pickup') then w=(country=='US' or country=='CA' or country=='AU') and 1.35 or 0.65
  elseif key:find('vivace') or key:find('covet') then w=city and 1.35 or 0.9
  elseif key:find('fullsize') or key:find('bastion') then w=country=='US' and 1.25 or 0.8 end
  return w
end
return M
