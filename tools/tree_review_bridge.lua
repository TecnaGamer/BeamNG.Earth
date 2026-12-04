-- Explicit isolated review profile; commands are local files, no listening network service.
local M = {}
local elapsed, booted, last = 0,false,nil
function M.onInit() setExtensionUnloadMode(M,'manual') end
function M.onUpdate(dt)
  elapsed = elapsed + dt
  if not booted and elapsed > 6 then
    booted=true
    core_modmanager.enableModsAfterUpdate()
    freeroam_freeroam.startFreeroam('/levels/smallgrid/info.json')
  end
  local command=readFile('/tree_review_command.lua')
  if command and command ~= last then
    last=command
    local fn,err=loadstring(command)
    local ok,result=false,err
    if fn then ok,result=pcall(fn) end
    jsonWriteFile('/tree_review_result.json',{n=command:match('^%-%- (%d+)'),ok=ok,result=result},true)
  end
end
return M
