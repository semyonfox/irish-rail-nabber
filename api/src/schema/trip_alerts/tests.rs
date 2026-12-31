use super::*;

#[test]
fn only_accepts_canonical_https_push_endpoints() {
    for endpoint in [
        "https://fcm.googleapis.com/fcm/send/example",
        "https://updates.push.services.mozilla.com/wpush/v2/example",
        "https://web.push.apple.com/example",
        "https://wns2-db5p.notify.windows.com/w/?token=example",
    ] {
        assert!(allowed_endpoint(endpoint));
    }
    for endpoint in [
        "http://web.push.apple.com/example",
        "https://fcm.googleapis.com.other.example/x",
        "https://fcm.googleapis.com@other.example/x",
        "https://user@web.push.apple.com/x",
        "https://web.push.apple.com:8080/x",
        "https://othernotify.windows.com/x",
        "https://unrelated.example.notify.windows.com/x",
        "https://127.0.0.1/x",
        "https://updates.push.services.mozilla.com/x#fragment",
        "https://web.push.apple.com/",
    ] {
        assert!(!allowed_endpoint(endpoint));
    }
}

#[tokio::test]
#[ignore = "needs disposable PostgreSQL via TEST_DATABASE_URL"]
async fn alert_ownership_and_device_erasure() {
    use async_graphql::{Request, Variables};
    use serde_json::json;
    use sqlx::postgres::PgPoolOptions;
    let pool = PgPoolOptions::new()
        .max_connections(1)
        .connect(&std::env::var("TEST_DATABASE_URL").unwrap())
        .await
        .unwrap();
    sqlx::raw_sql(
        "SET search_path=pg_temp;
        CREATE TEMP TABLE bus_trip_update_freshness (id int);
        CREATE TEMP TABLE stations(station_code text);
        INSERT INTO stations VALUES ('GALWY'),('HSTON');",
    )
    .execute(&pool)
    .await
    .unwrap();
    sqlx::raw_sql(include_str!(
        "../../../../migrations/006_add_api_daily_usage.sql"
    ))
    .execute(&pool)
    .await
    .unwrap();
    sqlx::raw_sql(include_str!("../../../../migrations/034_trip_alerts.sql"))
        .execute(&pool)
        .await
        .unwrap();
    let schema = crate::schema::build_schema(pool.clone(), crate::state::QueryCache::new());
    let run = |q: &'static str, vars| {
        schema.execute(
            Request::new(q)
                .variables(Variables::from_json(vars))
                .data(TripAlertConfig {
                    enabled: !q.contains("deleteAlertDevice"),
                    android_push: true,
                    web_push_public_key: Some("test-only".into()),
                })
                .data(AlertIp("test-only".into())),
        )
    };
    let register =
        "mutation($input:AlertDeviceInput!){ registerAlertDevice(input:$input){ id token } }";
    let mut tokens = Vec::new();
    for n in 1..=2 {
        let address = format!("private_test_endpoint_{n}:0123456789abcdef");
        let r = run(
            register,
            json!({"input":{"kind":"ANDROID","endpoint":address}}),
        )
        .await;
        assert!(r.errors.is_empty());
        tokens.push(r.data.into_json().unwrap()["registerAlertDevice"]["token"].clone());
    }
    let save = "mutation($token:String!,$id:String){saveTripAlert(token:$token,id:$id,input:{mode:RAIL,from:\"HSTON\",to:\"GALWY\",days:[1],startsAt:\"23:00\",endsAt:\"01:00\"}){id minDelayMinutes}}";
    let r = run(save, json!({"token":tokens[0]})).await;
    assert!(r.errors.is_empty());
    let alert = &r.data.into_json().unwrap()["saveTripAlert"];
    assert_eq!(alert["minDelayMinutes"], 10);
    let delete = "mutation($token:String!,$id:String!){deleteTripAlert(token:$token,id:$id)}";
    for token in [tokens[1].clone(), json!("private_unknown_token")] {
        for q in [delete, save] {
            let r = run(q, json!({"token":token,"id":alert["id"]})).await;
            assert_eq!(r.errors.len(), 1);
            assert!(r.errors[0].message == "Alert not found");
        }
    }
    let read = "mutation($token:String!){alertDevice(token:$token){quietStartsAt quietEndsAt alerts{id mode}}}";
    let r = run(read, json!({"token":tokens[0]})).await;
    assert!(r.errors.is_empty());
    let device = &r.data.into_json().unwrap()["alertDevice"];
    assert_eq!(device["quietStartsAt"], "22:00");
    assert_eq!(device["alerts"][0]["id"], alert["id"]);
    let r = run(read, json!({"token":tokens[1]})).await;
    assert_eq!(
        r.data.into_json().unwrap()["alertDevice"]["alerts"],
        json!([])
    );
    sqlx::query("INSERT INTO rail_trip_alert_log (alert_id,subscriber_id,mode,stage,service_date,train_code,decided_at,
        decision,scheduled_departure,cancelled,evidence) SELECT id,subscriber_id,mode,'log',current_date,'A1',now(),
        'delayed',now(),false,'{}' FROM rail_trip_alerts").execute(&pool).await.unwrap();
    let update = run(save, json!({"token":tokens[0],"id":alert["id"]})).await;
    assert!(update.errors.is_empty());
    for n in 3..=21 {
        let address = format!("private_test_endpoint_{n}:0123456789abcdef");
        let r = run(
            register,
            json!({"input":{"kind":"ANDROID","endpoint":address}}),
        )
        .await;
        assert_eq!(r.errors.is_empty(), n <= 20);
    }
    let again =
        json!({"input":{"kind":"ANDROID","endpoint":"private_test_endpoint_2:0123456789abcdef"}});
    sqlx::query("DELETE FROM api_daily_usage")
        .execute(&pool)
        .await
        .unwrap();
    assert!(run(register, again).await.errors.is_empty());
    let keys = json!({"p256dh":format!("B{}", "A".repeat(86)),"auth":"A".repeat(22)});
    let web = json!({"input":{"kind":"WEB","endpoint":"https://web.push.apple.com/x","keys":keys}});
    assert!(run(register, web).await.errors.is_empty());
    assert!(run(read, json!({"token":tokens[1]})).await.errors[0].message == "Alert not found");
    let moved = run(
        "mutation($token:String!,$to:String!){setAlertAddress(token:$token,endpoint:$to)}",
        json!({"token":tokens[0],"to":"private_test_endpoint_3:0123456789abcdef"}),
    )
    .await;
    assert!(moved.errors.is_empty());
    let r = run(read, json!({"token":tokens[0]})).await;
    assert_eq!(
        r.data.into_json().unwrap()["alertDevice"]["alerts"][0]["id"],
        alert["id"]
    );
    assert_eq!(
        sqlx::query_scalar::<_, i64>(
            "SELECT count(*) FROM rail_push_subscribers WHERE endpoint LIKE 'private_test_endpoint_3:%'"
        )
        .fetch_one(&pool)
        .await
        .unwrap(),
        1
    );
    let r = run(
        "mutation($token:String!){deleteAlertDevice(token:$token)}",
        json!({"token":tokens[0]}),
    )
    .await;
    assert!(r.errors.is_empty());
    assert!(sqlx::query_scalar::<_, bool>(
        "SELECT subscriber_id IS NULL AND alert_id IS NULL
        AND NOT EXISTS(SELECT FROM rail_trip_alerts) FROM rail_trip_alert_log"
    )
    .fetch_one(&pool)
    .await
    .unwrap());
    assert!(run(read, json!({"token":tokens[0]})).await.errors[0].message == "Alert not found");
    let bad = run(
        register,
        json!({"input":{"kind":"ANDROID","endpoint":{"invalid":"private_test_endpoint"}}}),
    )
    .await;
    let mut err = bad.errors.into_iter().next().unwrap();
    redact_alert_error(&mut err);
    assert!(!serde_json::to_string(&err)
        .unwrap()
        .contains("private_test_endpoint"));
}
