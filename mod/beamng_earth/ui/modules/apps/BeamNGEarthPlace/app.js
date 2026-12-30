// BeamNG.Earth: the city and region you are in, over the minimap's coordinates (GitHub #2235), as a UI app
// (lua/ge/extensions/beamngEarth/hudapps.lua placeLabel), while the status bar, which says it too, is off. A name
// longer than the app ends in "...".
angular.module('beamng.apps')
.directive('beamngEarthPlace', [function () {
  return {
    template:
      '<div class="bngApp" style="width:100%;height:100%;background:transparent;box-shadow:none;' +
        'display:flex;justify-content:center;align-items:flex-end;">' +
        '<span ng-show="place && !hidden" title="{{ place }}" style="display:block;max-width:100%;box-sizing:border-box;' +
          'background:rgba(20,20,20,0.75);color:#fff;border-radius:4px;padding:2px 8px;font-size:15px;font-weight:600;' +
          'line-height:1.3;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{{ place }}</span>' +
      '</div>',
    replace: true,
    link: function (scope) {
      'use strict'
      scope.place = ''
      scope.hidden = false
      var hello = function (on) {
        bngApi.engineLua('if beamngEarth_core and beamngEarth_core.hudApp then beamngEarth_core.hudApp("place", ' + on + ') end')
      }
      scope.$on('BeamNGEarthHud', function (event, data) {
        scope.$evalAsync(function () {
          scope.place = (data && data.place) || ''
          scope.hidden = !!(data && data.hidden)
        })
      })
      hello(true)
      var again = setInterval(function () { hello(true) }, 3000)   // (after a Lua reload the mod forgets the app)
      scope.$on('$destroy', function () { clearInterval(again); hello(false) })
    }
  }
}]);
