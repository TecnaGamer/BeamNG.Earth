-- The full car a simplified one stands in for (trafficstyles/topspec.lua).
-- luajit mod/tests/test_trafficstyles_topspec.lua
--
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local T = require('beamngEarth/trafficstyles/topspec')
local pass, fail = 0, 0
local function check(name, ok, extra)
  if ok then pass = pass + 1 else fail = fail + 1 print('FAIL ' .. name .. (extra ~= nil and (' ' .. tostring(extra)) or '')) end
end
local function C(hp, kmh, kind, prop) return { Power = hp, ['Top Speed'] = kmh / 3.6, ['Config Type'] = kind or 'Factory', Propulsion = prop or 'ICE' } end
local M = {
  etkc = { kc4_250_A = C(261, 248), kc6_360_A = C(366, 248), kc6x_310d_A = C(312, 248), kc6x_trackday_A = C(464, 313, 'Race'), junk = {} },
  sunburst2 = { base_EU_M = C(113, 192), base_EU_wagon_M = C(113, 183), sport_RS2_DCT = C(296, 267), sport_RS2_wagon_DCT = C(296, 264) },
  bastion = { base_v6_A = C(284, 198), sport_A = C(374, 224), sport_gt_A = C(488, 224), battlehawk_A = C(717, 336) },
  vivace = { vivace_110_M = C(110, 195), vivace_E = C(193, 159, nil, 'Electric'), ardente_ev = C(321, 179, nil, 'Electric'),
    ardente_190d_M = C(192, 228), ardente_S_310_M = C(310, 268), tograc_qE = C(361, 179, nil, 'Electric') },
}
local function find(k) return T.find(k, function(m) return M[m] end) or {} end
check('KC6: the factory one, not the track car', find('etkc_kc6').from == 'etkc/kc6_360_A', find('etkc_kc6').from)
check('KC4, the European one too', find('etkc_eu_kc4').from == 'etkc/kc4_250_A')
check('a sedan and a wagon', find('sunburst2_eu_sedan_base').hp == 113 and find('sunburst2_eu_wagon_sport').from == 'sunburst2/sport_RS2_wagon_DCT')
check('a base and a sport one', find('bastion_base').hp == 284 and find('bastion_sport').hp == 488)
check('a trim of no name known: the weakest', find('bastion_luxe').hp == 284)
check('Ardente and Tograc in the Vivace\'s folder', find('ardente_standard').from == 'vivace/ardente_190d_M' and find('ardente_sport').hp == 310)
check('the electric ones among the electric ones only', find('ardente_ev').from == 'vivace/ardente_ev' and find('tograc_ev').from == 'vivace/tograc_qE'
  and find('vivace_ev').from == 'vivace/vivace_E' and find('vivace_base').from == 'vivace/vivace_110_M')
check('no full car: nothing', T.find('robotvan_stock', function() return nil end) == nil and T.find(nil, function() end) == nil and T.find('', function() end) == nil)
check('the line for the car', T.command({ ms = 68.888, hp = 366 }) == '_tdsTopSpec = { ms = 68.89, hp = 366 }' and T.command(nil) == '_tdsTopSpec = false')
print(string.format('%d passed, %d failed', pass, fail))
os.exit(fail == 0 and 0 or 1)
