# Groundwater: method and checks

Written by `scripts/groundwater_method.py` on 2026-12-27. Method: `nmwater/derived/groundwater.py`.

A winter is November to March, named by the year it ends. The newest one used is **2026**. Each well is compared with itself; a basin's figure is the median of its wells' changes and needs 5 wells. Positive is deeper. Within 1 ft is "about the same". Sources: usgs, isc_sevenrivers.

## 1 winter earlier

735 wells in 35 basins; 30 basins have a figure.

| basin | wells | median_ft | deeper | shallower | steady |
| --- | --- | --- | --- | --- | --- |
| Rio Grande: Albuquerque and Belen | 149 | 0.08 | 15 | 11 | 123 |
| Lower Rio Grande | 141 | 1.36 | 81 | 7 | 53 |
| Rio Grande: Española and Santa Fe | 34 | 0.04 | 6 | 6 | 22 |
| Tucumcari | 34 | -0.3 | 3 | 12 | 19 |
| Lea County | 34 | 0.35 | 7 | 0 | 27 |
| Mimbres | 28 | -0.24 | 5 | 7 | 16 |
| Rio Grande: San Agustin Plains | 25 | 0.06 | 3 | 0 | 22 |
| Estancia | 23 | 0.94 | 11 | 3 | 9 |
| Fort Sumner | 17 | -0.03 | 1 | 1 | 15 |
| Canadian River | 16 | -0.11 | 5 | 3 | 8 |
| Carlsbad | 16 | 0.19 | 6 | 5 | 5 |
| Upper Pecos | 16 | 0.2 | 4 | 4 | 8 |
| Roswell | 15 | 0.09 | 7 | 7 | 1 |
| Curry County | 15 | -0.01 | 1 | 0 | 14 |
| Capitan | 14 | -0.21 | 1 | 4 | 9 |
| Gila San Francisco | 14 | 0.56 | 6 | 0 | 8 |
| Animas | 13 | 0.41 | 4 | 0 | 9 |
| Rio Grande: Socorro | 13 | 0.15 | 3 | 3 | 7 |
| Tularosa | 13 | 0.7 | 5 | 0 | 8 |
| Hondo | 12 | 1.96 | 8 | 1 | 3 |
| Portales | 12 | -0.12 | 0 | 2 | 10 |
| San Juan | 10 | 0.15 | 2 | 1 | 7 |
| Penasco | 9 | 0.81 | 4 | 1 | 4 |
| San Simon | 9 | 0.89 | 4 | 0 | 5 |
| Rio Grande: Taos and Chama | 8 | 0.59 | 2 | 0 | 6 |
| Lordsburg | 8 | 0.5 | 2 | 1 | 5 |
| Bluewater | 7 | -1.2 | 1 | 4 | 2 |
| Causey Lingo | 7 | -0.04 | 2 | 0 | 5 |
| Playas | 7 | 1.52 | 5 | 0 | 2 |
| Clayton | 7 | 0.16 | 2 | 0 | 5 |
| Gallup | 3 | – | 0 | 0 | 3 |
| Mount Riley | 2 | – | 1 | 0 | 1 |
| Jal | 2 | – | 0 | 0 | 2 |
| Nutt Hockett | 1 | – | 0 | 0 | 1 |
| Sandia | 1 | – | 0 | 1 | 0 |

## 10 winters earlier

429 wells in 25 basins; 14 basins have a figure.

| basin | wells | median_ft | deeper | shallower | steady |
| --- | --- | --- | --- | --- | --- |
| Rio Grande: Albuquerque and Belen | 134 | -1.41 | 11 | 74 | 49 |
| Lower Rio Grande | 96 | 2.76 | 80 | 5 | 11 |
| Lea County | 35 | 3.46 | 24 | 1 | 10 |
| Portales | 27 | 0.94 | 13 | 5 | 9 |
| Rio Grande: Española and Santa Fe | 27 | 1.22 | 15 | 6 | 6 |
| Rio Grande: San Agustin Plains | 23 | 0.16 | 3 | 4 | 16 |
| Roswell | 15 | 16.89 | 14 | 0 | 1 |
| Capitan | 14 | -0.53 | 5 | 7 | 2 |
| Curry County | 8 | 1.31 | 4 | 0 | 4 |
| Causey Lingo | 7 | -0.81 | 2 | 3 | 2 |
| Estancia | 6 | 20.51 | 6 | 0 | 0 |
| Clayton | 6 | 1.73 | 4 | 0 | 2 |
| Upper Pecos | 6 | -2.62 | 1 | 4 | 1 |
| Carlsbad | 5 | 5.51 | 5 | 0 | 0 |
| San Juan | 4 | – | 2 | 2 | 0 |
| Bluewater | 4 | – | 1 | 3 | 0 |
| Rio Grande: Taos and Chama | 2 | – | 0 | 2 | 0 |
| Rio Grande: Socorro | 2 | – | 2 | 0 | 0 |
| Canadian River | 1 | – | 0 | 1 | 0 |
| Fort Sumner | 1 | – | 1 | 0 | 0 |
| Gallup | 1 | – | 0 | 1 | 0 |
| Jal | 1 | – | 1 | 0 | 0 |
| Sandia | 1 | – | 0 | 1 | 0 |
| Tucumcari | 1 | – | 0 | 1 | 0 |
| Tularosa | 1 | – | 1 | 0 | 0 |

## Left out

- 18 pumping wells (`catalog/groundwater_excluded_wells.yaml`).
- 1444 readings from 365 wells flagged as pumping or fouled.

## Changes over 50 ft in one winter

1 wells. They stay in (a median barely moves) and each shows on its basin page.

| well | name | basin | change_ft |
| --- | --- | --- | --- |
| usgs:321028107452901 | 24S.09W.34.23333 601 | Mimbres | 79.0 |

## Flowing wells

2 wells have water above the land surface in winter 2026 (a negative depth). They compare like any other.

## Wells that may be held twice

Seven Rivers and USGS points within about 50 m. Both are kept unless shown to be the same well.

| isc | usgs | isc_ft | usgs_ft |
| --- | --- | --- | --- |
| isc_sevenrivers:180 | usgs:323705104225501 | 39.8 | – |

## Does the month of reading matter?

Basins where comparing only months read in both winters moves the figure by more than 1 ft.

| basin | winters | wells | whole_winter_ft | same_months_ft |
| --- | --- | --- | --- | --- |
| Roswell | 10 | 15 | 16.9 | 18.4 |
