use std::sync::{Arc, Mutex};

use axum::{extract::State, http::StatusCode, routing::post, Json, Router};
use reqwest::Client;
use serde_json::{json, Value};
use sqlx::postgres::PgPoolOptions;

use super::{
    answer_with_tools, chat_provider_unconfigured_error, chat_timeout_error, model_endpoint_error,
    non_blank_env_value, normalize_openai_base_url, summarize_result, ChatConfig, ChatResponse,
    ErrorResponse, ToolLimits,
};
use crate::{
    models::AuthUser,
    schema::{build_schema, types::RouteReliability},
    state::{AppState, QueryCache},
};

type ChatResult = Result<ChatResponse, (StatusCode, Json<ErrorResponse>)>;

#[derive(Clone)]
struct StubModel {
    replies: Arc<Mutex<Vec<Value>>>,
    requests: Arc<Mutex<Vec<Value>>>,
}

async fn stub_completion(State(stub): State<StubModel>, Json(body): Json<Value>) -> Json<Value> {
    stub.requests.lock().unwrap().push(body);
    let mut replies = stub.replies.lock().unwrap();
    let reply = if replies.len() > 1 {
        replies.remove(0)
    } else {
        replies[0].clone()
    };
    Json(reply)
}

async fn test_state() -> AppState {
    let pool = PgPoolOptions::new()
        .connect_lazy("postgres://127.0.0.1:1/unused")
        .unwrap();
    let cache = QueryCache::new();
    let route = RouteReliability {
        origin: "Testville".to_string(),
        destination: "Stubtown".to_string(),
        avg_late_minutes: 2.0,
        on_time_pct: 90.0,
        train_count: 4,
    };
    cache
        .route_reliability
        .insert("24:3".to_string(), Arc::new(vec![route]))
        .await;
    AppState {
        schema: build_schema(pool.clone(), cache),
        pool,
    }
}

fn test_user() -> AuthUser {
    AuthUser {
        id: uuid::Uuid::nil(),
        email: "rider@example.com".to_string(),
        role: "pro".to_string(),
    }
}

async fn chat_against_stub(
    replies: Vec<Value>,
    max_tool_iterations: usize,
    max_tool_calls_per_turn: usize,
) -> (ChatResult, Vec<Value>) {
    let stub = StubModel {
        replies: Arc::new(Mutex::new(replies)),
        requests: Arc::default(),
    };
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let app = Router::new()
        .route("/v1/chat/completions", post(stub_completion))
        .with_state(stub.clone());
    let server = tokio::spawn(async move { axum::serve(listener, app).await });

    let cfg = ChatConfig {
        api_key: "test-key".to_string(),
        model: "stub-model".to_string(),
        base_url: format!("http://{addr}/v1"),
        max_tokens: 100,
        max_tool_iterations,
        max_tool_calls_per_turn,
        tool_result_max_chars: 3500,
        request_timeout_secs: 5,
        limits: ToolLimits {
            station_board_limit: 120,
            station_delay_stats_limit: 40,
            station_delay_stats_hours: 168,
            hourly_delay_hours: 168,
            route_hours: 720,
            route_min_trains: 3,
            live_trains_limit: 200,
        },
    };
    let result = answer_with_tools(
        &test_state().await,
        &test_user(),
        &Client::new(),
        cfg,
        "trains from Bray",
    )
    .await;
    server.abort();
    let requests = stub.requests.lock().unwrap().clone();
    (result, requests)
}

fn tool_turn(calls: &[(&str, &str, &str)]) -> Value {
    let tool_calls = calls
            .iter()
            .map(|(id, name, arguments)| {
                json!({ "id": id, "type": "function", "function": { "name": name, "arguments": arguments } })
            })
            .collect::<Vec<_>>();
    json!({ "choices": [{
            "message": { "role": "assistant", "content": null, "tool_calls": tool_calls },
            "finish_reason": "tool_calls"
        }] })
}

fn answer_turn(content: &str) -> Value {
    json!({ "choices": [{
            "message": { "role": "assistant", "content": content },
            "finish_reason": "stop"
        }] })
}

fn tool_replies(request: &Value) -> Vec<(String, String)> {
    request["messages"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|message| message["role"] == "tool")
        .map(|message| {
            (
                message["tool_call_id"].as_str().unwrap().to_string(),
                message["content"].as_str().unwrap().to_string(),
            )
        })
        .collect()
}

#[tokio::test]
async fn failed_tool_call_goes_back_to_the_model() {
    let (result, requests) = chat_against_stub(
        vec![
            tool_turn(&[("call_1", "station_board", r#"{"stationName":"Bray"}"#)]),
            answer_turn("Bray has a train every 10 minutes."),
        ],
        3,
        3,
    )
    .await;

    assert_eq!(result.unwrap().answer, "Bray has a train every 10 minutes.");
    let replies = tool_replies(&requests[1]);
    assert_eq!(replies.len(), 1);
    assert_eq!(replies[0].0, "call_1");
    assert!(replies[0].1.contains("stationCode"), "{}", replies[0].1);
}

#[tokio::test]
async fn tool_round_on_the_last_iteration_still_gets_an_answer() {
    let (result, requests) = chat_against_stub(
        vec![
            tool_turn(&[("call_1", "route_reliability", "{}")]),
            answer_turn("Testville to Stubtown is mostly on time."),
        ],
        1,
        3,
    )
    .await;

    assert_eq!(
        result.unwrap().answer,
        "Testville to Stubtown is mostly on time."
    );
    assert_eq!(requests.len(), 2);
    assert!(tool_replies(&requests[1])[0].1.contains("Testville"));
    assert_eq!(requests[1]["tool_choice"], "none");
}

#[tokio::test]
async fn empty_reply_fails_at_once_without_resending() {
    let (result, requests) = chat_against_stub(
        vec![json!({ "choices": [{
                "message": { "role": "assistant", "content": "" },
                "finish_reason": "length"
            }] })],
        3,
        3,
    )
    .await;

    let (status, body) = result.unwrap_err();
    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert_eq!(body.code, Some("model_empty_reply"));
    assert_eq!(requests.len(), 1);
}

#[tokio::test]
async fn tool_calls_over_the_turn_cap_are_answered_not_fatal() {
    let (result, requests) = chat_against_stub(
        vec![
            tool_turn(&[
                ("call_1", "route_reliability", "{}"),
                ("call_2", "route_reliability", "{}"),
            ]),
            answer_turn("Done."),
        ],
        3,
        1,
    )
    .await;

    assert_eq!(result.unwrap().answer, "Done.");
    let ids = tool_replies(&requests[1])
        .into_iter()
        .map(|(id, _)| id)
        .collect::<Vec<_>>();
    assert_eq!(ids, ["call_1", "call_2"]);
}

#[tokio::test]
async fn final_reply_cannot_start_another_tool_round() {
    let (result, requests) = chat_against_stub(
        vec![tool_turn(&[("call_1", "route_reliability", "{}")])],
        1,
        1,
    )
    .await;
    let (status, body) = result.unwrap_err();
    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert_eq!(body.code, Some("model_tool_limit"));
    assert_eq!(requests.len(), 2);
}

#[tokio::test]
async fn tool_round_keeps_assistant_context_and_limits_actual_lookups() {
    let mut turn = tool_turn(&[
        ("call_1", "route_reliability", "{}"),
        ("call_2", "route_reliability", "{}"),
    ]);
    turn["choices"][0]["message"]["content"] = json!("Checking the route.");
    let (result, requests) = chat_against_stub(vec![turn, answer_turn("Done.")], 1, 1).await;
    assert_eq!(result.unwrap().tools.len(), 1);
    assert_eq!(requests[1]["messages"][2]["content"], "Checking the route.");
    assert!(tool_replies(&requests[1])[1].1.contains("limit"));
}

#[test]
fn base_url_keeps_existing_version_paths() {
    for (configured, endpoint) in [
        (
            "https://api.moonshot.ai/v1",
            "https://api.moonshot.ai/v1/chat/completions",
        ),
        (
            "https://api.openai.com",
            "https://api.openai.com/v1/chat/completions",
        ),
        (
            "https://generativelanguage.googleapis.com/v1beta/openai/",
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        ),
        (
            "https://api.openai.com/v1/chat/completions",
            "https://api.openai.com/v1/chat/completions",
        ),
    ] {
        assert_eq!(normalize_openai_base_url(configured), endpoint);
    }
}

#[test]
fn long_tool_results_keep_whole_rows_and_say_how_many() {
    let stations = (0..170)
            .map(|index| json!({ "stationCode": format!("S{index:03}"), "stationDesc": format!("Station {index}") }))
            .collect::<Vec<_>>();
    let (content, truncated) = summarize_result(&Value::Array(stations), 3500);

    assert!(truncated);
    let (rows, note) = content.split_once('\n').expect("row note");
    let rows: Vec<Value> = serde_json::from_str(rows).expect("whole rows");
    assert!(rows.len() > 40, "only {} rows fit", rows.len());
    assert!(note.contains(&format!("{} of 170", rows.len())), "{note}");
}

#[test]
fn non_blank_env_value_ignores_empty_or_whitespace() {
    assert_eq!(non_blank_env_value(String::new()), None);
    assert_eq!(non_blank_env_value("   ".to_string()), None);
    assert_eq!(non_blank_env_value("\n\t".to_string()), None);
}

#[test]
fn non_blank_env_value_trims_config_values() {
    assert_eq!(
        non_blank_env_value("  https://api.moonshot.ai/v1  ".to_string()),
        Some("https://api.moonshot.ai/v1".to_string())
    );
}

#[test]
fn chat_provider_unconfigured_returns_service_unavailable() {
    let (status, _) = chat_provider_unconfigured_error();
    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
}

#[test]
fn provider_rate_limit_is_not_reported_as_user_quota() {
    let (status, body) = model_endpoint_error(StatusCode::TOO_MANY_REQUESTS);

    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(
        body.error,
        "the rail assistant's model provider is temporarily rate limited"
    );
    assert_eq!(body.code, Some("model_provider_rate_limited"));
}

#[test]
fn total_chat_timeout_has_a_typed_gateway_error() {
    let (status, body) = chat_timeout_error();

    assert_eq!(status, StatusCode::GATEWAY_TIMEOUT);
    assert_eq!(body.code, Some("chat_timeout"));
}

mod length_limit {
    use super::{
        super::{run_chat, ChatRequest},
        *,
    };

    static SETTINGS: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

    async fn chat_with_stub_settings(message: String) -> (ChatResult, usize) {
        let _turn = SETTINGS.lock().await;
        let stub = StubModel {
            replies: Arc::new(Mutex::new(vec![answer_turn("Reached the model.")])),
            requests: Arc::default(),
        };
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let app = Router::new()
            .route("/v1/chat/completions", post(stub_completion))
            .with_state(stub.clone());
        let server = tokio::spawn(async move { axum::serve(listener, app).await });
        std::env::set_var("LLM_API_KEY", "test-key");
        std::env::set_var("LLM_API_URL", format!("http://{addr}/v1"));
        let result = run_chat(
            test_state().await,
            Some(test_user()),
            ChatRequest { message },
        )
        .await;
        std::env::remove_var("LLM_API_KEY");
        std::env::remove_var("LLM_API_URL");
        server.abort();
        let sent = stub.requests.lock().unwrap().len();
        (result.map(|Json(reply)| reply), sent)
    }

    #[tokio::test]
    async fn ordinary_message_reaches_the_model() {
        let (result, sent) = chat_with_stub_settings("🚆".repeat(2_000)).await;
        assert_eq!(result.unwrap().answer, "Reached the model.");
        assert_eq!(sent, 1);
    }

    #[tokio::test]
    async fn overlong_message_is_rejected_before_the_model() {
        let (result, sent) = chat_with_stub_settings("a".repeat(2_001)).await;
        assert_eq!(sent, 0, "the message reached the model");
        let (status, body) = result.unwrap_err();
        assert_eq!(status, StatusCode::PAYLOAD_TOO_LARGE);
        assert_eq!(body.code, Some("message_too_long"));
    }
}
