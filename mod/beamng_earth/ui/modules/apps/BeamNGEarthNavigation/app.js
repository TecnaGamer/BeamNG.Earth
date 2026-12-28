// BeamNG.Earth turn-by-turn navigation as a UI app (lua/ge/extensions/beamngEarth/navhud.lua works it out, hudapps.lua
// sends it): the next turn with its road and distance, the one after it, the lanes to take, what is left of the drive,
// and the speed limit. Empty without a GPS route.
angular.module('beamng.apps')
.directive('beamngEarthNavigation', [function () {
  var ARROW = 'fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"'
  return {
    template:
      '<div class="bngApp" style="width:100%;height:100%;background:transparent;box-shadow:none;display:flex;flex-direction:column;' +
        'justify-content:flex-end;font-family:inherit;color:#fff;">' +
        '<div ng-show="nav && !hidden" style="position:relative;">' +
          '<div ng-if="nav.limit" title="{{ nav.limit.text }}" style="display:flex;justify-content:flex-end;margin-bottom:6px;">' +
            '<div ng-if="nav.limit.us" ng-style="{background: nav.limit.over ? \'#d42020\' : \'#fff\', color: nav.limit.over ? \'#fff\' : \'#111\',' +
              ' opacity: nav.limit.sure ? 1 : 0.6}" style="width:40px;height:50px;box-sizing:border-box;border-radius:5px;' +
              'border:2px solid #111;outline:2px solid #fff;text-align:center;line-height:1;padding-top:3px;">' +
              '<div style="font-size:8px;font-weight:700;line-height:8px;">SPEED<br>LIMIT</div>' +
              '<div style="font-size:22px;font-weight:800;margin-top:3px;">{{ nav.limit.text }}</div></div>' +
            '<div ng-if="!nav.limit.us" ng-style="{background: nav.limit.over ? \'#d42020\' : \'#fff\', color: nav.limit.over ? \'#fff\' : \'#111\',' +
              ' opacity: nav.limit.sure ? 1 : 0.6}" style="width:50px;height:50px;box-sizing:border-box;border-radius:50%;' +
              'border:5px solid #d42020;font-size:20px;font-weight:800;line-height:40px;text-align:center;">{{ nav.limit.text }}</div>' +
          '</div>' +
          '<div ng-if="nav.left" style="border-radius:8px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.45);">' +
            '<div ng-if="nav.rerouting" style="background:#8a5d08;padding:5px 12px;font-size:13px;">{{ nav.rerouting }}</div>' +
            '<div ng-if="nav.arrow" style="background:rgba(12,92,60,.94);padding:8px 12px;display:flex;align-items:center;">' +
              '<svg viewBox="0 0 24 24" width="52" height="52" style="flex:none;margin-right:12px;">' +
                '<path ng-attr-d="{{ nav.arrow }}" stroke-width="2.6" ' + ARROW + '/></svg>' +
              '<div style="min-width:0;line-height:1.2;">' +
                '<div style="font-size:24px;font-weight:700;font-variant-numeric:tabular-nums;">{{ nav.dist }}</div>' +
                '<div style="font-size:15px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">{{ nav.road || nav.action }}</div>' +
                '<div ng-if="nav.road" style="font-size:12px;opacity:.85;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' +
                  '{{ nav.action }}<span ng-if="nav.toward"> &#183; {{ nav.toward }}</span></div>' +
              '</div>' +
            '</div>' +
            '<div ng-if="nav.lanes" style="background:rgba(8,66,43,.94);padding:3px 8px;display:flex;justify-content:center;">' +
              '<svg ng-repeat="lane in nav.lanes track by $index" viewBox="0 0 24 24" width="26" height="26" style="margin:0 3px;"' +
                ' ng-style="{opacity: lane.ok ? 1 : 0.35}"><path ng-attr-d="{{ lane.arrow }}" stroke-width="2.4" ' + ARROW + '/></svg>' +
            '</div>' +
            '<div ng-if="nav.thenArrow" style="background:rgba(8,66,43,.94);padding:3px 12px;display:flex;align-items:center;font-size:13px;">' +
              '<svg viewBox="0 0 24 24" width="20" height="20" style="flex:none;margin-right:8px;">' +
                '<path ng-attr-d="{{ nav.thenArrow }}" stroke-width="3" ' + ARROW + '/></svg>' +
              '<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">{{ nav.thenText }}</span></div>' +
            '<div style="background:rgba(10,12,16,.82);padding:5px 12px;font-size:13px;line-height:1.35;font-variant-numeric:tabular-nums;">' +
              '<div style="display:flex;justify-content:space-between;">' +
                '<b>{{ nav.arrival }}</b><span>{{ nav.time }}</span><span>{{ nav.left }}</span></div>' +
              '<div ng-if="nav.stop" style="opacity:.75;">{{ nav.stop }}</div>' +
              '<div ng-if="nav.on" style="opacity:.75;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">{{ nav.on }}</div>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>',
    replace: true,
    scope: true,
    link: function (scope, element) {
      'use strict'
      // (as the credits app: the game's host of this app clips at the layout's height; the card grows upward with lanes)
      setTimeout(function () {
        var el = element && element[0]
        var host = el && el.closest && el.closest('.ui-app-host')
        if (host) host.style.overflow = 'visible'
      }, 0)
      scope.nav = null
      scope.hidden = false
      var hello = function (on) {
        bngApi.engineLua('if beamngEarth_core and beamngEarth_core.hudApp then beamngEarth_core.hudApp("nav", ' + on + ') end')
      }
      scope.$on('BeamNGEarthHud', function (event, data) {
        scope.$evalAsync(function () {
          scope.nav = (data && data.nav) || null
          scope.hidden = !!(data && data.hidden)
        })
      })
      hello(true)
      var again = setInterval(function () { hello(true) }, 3000)
      scope.$on('$destroy', function () { clearInterval(again); hello(false) })
    }
  }
}]);
