INSERT INTO stations(station_code,station_desc) VALUES ('HSTON','Heuston'),('GALWY','Galway');
INSERT INTO rail_push_subscribers(id,kind,token_hash,endpoint,quiet_start,quiet_end)
VALUES ('11111111-1111-4111-8111-111111111111','expo',sha256('fixture'),'ExponentPushToken[test_endpoint_not_real_01]',
    (now() AT TIME ZONE 'Europe/Dublin' + interval '3 hours')::time,
    (now() AT TIME ZONE 'Europe/Dublin' + interval '4 hours')::time);
INSERT INTO rail_trip_alerts(subscriber_id,mode,from_codes,to_codes,days,starts_at,ends_at,min_delay_minutes)
SELECT id,'rail',ARRAY['HSTON'],ARRAY['GALWY'],ARRAY[1,2,3,4,5,6,7],
    (now() AT TIME ZONE 'Europe/Dublin')::time,
    (now() AT TIME ZONE 'Europe/Dublin' + interval '2 hours')::time,10
FROM rail_push_subscribers;
INSERT INTO fetch_history(endpoint,status,fetched_at)
SELECT e,'success',now() AT TIME ZONE 'UTC' FROM unnest(ARRAY['getStationDataByCodeXML','getTrainMovementsXML']) e;
INSERT INTO rail_timetable_calls(service_date,train_code,trip_id,stop_order,station_code,arrival,departure)
VALUES (current_date,'A1','t',1,'HSTON',now(),now()+interval '10 minutes'),
       (current_date,'A1','t',2,'GALWY',now()+interval '1 hour',now()+interval '1 hour');
INSERT INTO train_movements(train_code,train_date,location_code,location_order,location_type,
    scheduled_departure,expected_departure,fetched_at)
VALUES ('A1',current_date,'HSTON',1,'O',
    (now() AT TIME ZONE 'Europe/Dublin' + interval '10 minutes')::time,
    (now() AT TIME ZONE 'Europe/Dublin' + interval '22 minutes')::time,now() AT TIME ZONE 'UTC');
