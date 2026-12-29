-- 観察と同じ追記専用の行に保存する。旧記録の同包・包数は不明のまま残す。
ALTER TABLE pharmacy_home_observations ADD COLUMN packet TEXT
    CHECK (packet IS NULL OR (
        typeof(packet)='text' AND json_valid(packet) AND json_type(packet)='object'
        AND source='direct' AND result='set' AND precision IN ('day','minute') AND observed_at!=''
        AND timing NOT IN ('unknown','prn') AND starts_on!='' AND ends_on!=''
        AND json_type(packet,'$.packet_id') IS 'text' AND length(json_extract(packet,'$.packet_id'))=32
        AND json_type(packet,'$.members') IS 'array' AND json_array_length(packet,'$.members') BETWEEN 1 AND 60
        AND json_type(packet,'$.starts_on') IS 'text' AND json_type(packet,'$.ends_on') IS 'text'
        AND json_extract(packet,'$.starts_on') BETWEEN starts_on AND ends_on
        AND json_extract(packet,'$.ends_on') BETWEEN json_extract(packet,'$.starts_on') AND ends_on
        AND (json_extract(packet,'$.packets_per_dose') IS NULL OR
             (json_type(packet,'$.packets_per_dose')='integer' AND json_extract(packet,'$.packets_per_dose') BETWEEN 1 AND 20))
    ));
