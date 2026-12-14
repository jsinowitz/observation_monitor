-- Run once in the Supabase SQL Editor if you already ran setup.sql.
-- Regroups stations into "TAF Airports" / "Other Airports", sets the
-- display order, and removes three sites that have no weather sensor
-- (or had the wrong identifier).

update public.asos_stations s
set region = v.region, sort_order = v.sort_order, county = coalesce(v.county, s.county)
from (values
  ('KTUL','TAF Airports',    1, null), ('KRVS','TAF Airports',    2, null),
  ('KROG','TAF Airports',    3, null), ('KXNA','TAF Airports',    4, null),
  ('KFSM','TAF Airports',    5, null), ('KFYV','TAF Airports',    6, null),
  ('KBVO','TAF Airports',    7, null), ('KMLC','TAF Airports',    8, null),
  ('KASG','Other Airports', 20, null), ('KVBT','Other Airports', 21, null),
  ('KGMJ','Other Airports', 22, null), ('KSLG','Other Airports', 23, null),
  ('KTQH','Other Airports', 24, null), ('KGCM','Other Airports', 25, null),
  ('KJSV','Other Airports', 26, null), ('KOKM','Other Airports', 27, null),
  ('KMKO','Other Airports', 28, null), ('KMIO','Other Airports', 29, null),
  ('KRKR','Other Airports', 30, null), ('K1K8','Other Airports', 31, 'Craig'),
  ('KGZL','Other Airports', 32, null), ('KH71','Other Airports', 33, null),
  ('KHHW','Other Airports', 34, null)
) as v(station_id, region, sort_order, county)
where s.station_id = v.station_id;

-- No AWOS at Pawhuska or Eufaula; Ozark-Franklin County is 7M5, not KOZC.
delete from public.asos_stations where station_id in ('KH76', 'KF08', 'KOZC');

select station_id, name, region, sort_order from public.asos_stations order by sort_order;
