# MapLibre Tiles (MLT)

Die Viz lädt die Steigungs-Ways als MapLibre Tiles (MLT) in PMTiles
(`encoding: 'mlt'` in `viz/js/map/initMap.js`, MapLibre GL JS ≥ 5.12).

## Bauen

Seit dem Umstieg auf [manby](https://github.com/birkskyum/manby) entsteht
MLT in einem Schritt:

```bash
viz/preprocessing/build_pmtiles.sh output/berlin_gradients.parquet berlin_v03
# → viz/data/berlin_v03.mlt.pmtiles
```

manby versteht tippecanoes Optionen und schreibt mit `--tile-format=mlt`
direkt MLT. Damit entfallen der frühere Zwei-Schritt-Weg (tippecanoe → MVT →
`mlt-encode.jar`), das Bereinigen der PMTiles-Metadaten für den Java-Encoder
und die Kontrolle auf verlorene Kacheln. Zum Vergleich lässt sich weiterhin
MVT bauen:

```bash
TILE_FORMAT=mvt viz/preprocessing/build_pmtiles.sh output/berlin_gradients.parquet berlin_v03
```

## Typen

`-T <spalte>:<typ>` in `build_pmtiles.sh` hält die Spaltentypen einheitlich
(Gradienten als float, `osm_id` als String, Flags als bool). Die Viz verlässt
sich darauf, u. a. filtert sie per `['to-number', ['get', 'osm_id']]`.

## Prüfen

```bash
uv run manby stats viz/data/berlin_v03.mlt.pmtiles
uv run manby serve viz/data/berlin_v03.mlt.pmtiles --open
```

Die Notizen zum alten Java-Weg stehen in der Historie von
[vizsim-lab/gradients2osm](https://github.com/vizsim-lab/gradients2osm/blob/main/viz/preprocessing/MLT.md).
