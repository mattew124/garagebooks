# Leaflet (vendored)

[Leaflet](https://github.com/Leaflet/Leaflet) 1.9.4, BSD-2-Clause (`LICENSE` here), taken unmodified from the `leaflet`
npm package: `dist/leaflet.js` and `dist/leaflet.css`. `../stations.js` uses it to draw the map on which a petrol
station is chosen (only the controls and tiles the page uses: no marker images). The map's tiles come from
OpenStreetMap, which the page's Content-Security-Policy allows for that page alone. To update, replace both files from
a newer package and run the browser tests (`tests/e2e/test_workflows.py`).
