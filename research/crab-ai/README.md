# Crab.AI incubation and salmon ecosystem feature research

TODO (Sam): create a separate Crab.AI GitHub repository when ready. Incubate acquisition and experiments here first; reuse shared estuary features without changing production forecasts.

## Verified sources and acquisition backlog
- NOAA 1988 station-level density by size class, Jan–Sep, with bottom/surface salinity and temperature: https://www.webapps.nwfsc.noaa.gov/assets/26/6720_12142010_110036_McCabe.and.McConnell.1989a-rev.pdf (extract all tables, preserve station/date/units).
- NOAA 1983–85 survey and gear-adjusted abundance methodology: https://www.webapps.nwfsc.noaa.gov/assets/11/6726_12142010_155736_McCabe.et.al.1988-rev.pdf
- PNNL historical dredge/trawl density comparison: https://www.pnnl.gov/main/publications/external/technical_reports/PNNL-15385.pdf
- 2014–16 acoustic tagging archive, 18,087 event records, 17,851 occurrence records: https://members.oceantrack.org/ipt/resource?r=otnnoaainvestigationofdre (download archive; movement data, not unbiased density).
- ODFW offshore fishing effort GIS: https://gis.lcd.state.or.us/server/rest/services/Projects/OCMP_OceanPlanning_Human_Fisheries/MapServer/layers (layers 4–6, 2007–2020; contact ODFW before reuse outside offshore wind planning; effort is not abundance).
- Request ODFW bay crab pot CPUE and WDFW Columbia recreational creel microdata; availability unverified.
- Acquire NOAA tides/current, bathymetry, USGS discharge, bottom salinity/temp/oxygen, sediment, wind/waves, and prey surveys (krill, shrimp, squid, forage fish). Track source, license, spatial coverage, observation date and publication availability.

## Initial extracted density data
See companion CSV for four dates from NOAA 1988 Table 2 (total crabs/hectare; partial transcription, not full dataset). Stations 3 Ilwaco Channel, 6 Chinook Channel, 10 Flavel Bar. Trawl-based estimates not equivalent to pot CPUE.

## Chrome.AI experiment
Test lagged juvenile crab abundance and other prey/ecosystem indicators as candidate covariates for salmon forecasts, alongside salinity, discharge and existing tide/calendar/snowpack features. Crab density may proxy habitat rather than direct prey; do not assume causality. Historical surveys may not overlap training years; never fill decades with interpolated observations. Use availability-aware joins, year-held-out validation, baseline ridge/SVR comparisons and ablation; only promote features with reproducible out-of-year gains. No production changes.

## Crab.AI modeling
Target legal crab per pot pull and limit probability; collect all catches, releases, empty pulls, soak duration, gear, bait, depth, GPS, time, and effort. Model counts with negative binomial baseline and tree models; account for retention limits and gear selectivity. Test bottom salinity x depth x discharge. Keep personal fishing logs private, outside this public repository.

Status: source discovery and partial table extraction only; full archives and agency records not yet acquired.
