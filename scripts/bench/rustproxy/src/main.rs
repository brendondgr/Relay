//! Minimal relay hot path in Rust: parse the JSON body, rewrite `model`, force usage on streams,
//! forward to UPSTREAM over a pooled keep-alive client, and tee the SSE reply back (count events,
//! keep a 64 KB tail, read `usage` from it when the stream ends). One thread, like a pinned relay.
use bytes::Bytes;
use http_body_util::{combinators::BoxBody, BodyExt, Full};
use hyper::body::{Frame, Incoming};
use hyper::{server::conn::http1, service::service_fn, Request, Response};
use hyper_util::client::legacy::{connect::HttpConnector, Client};
use hyper_util::rt::{TokioExecutor, TokioIo};
use std::rc::Rc;
use std::time::Instant;

type B = BoxBody<Bytes, hyper::Error>;
const TAIL: usize = 65536;

struct Tee { tail: Vec<u8>, events: usize, t0: Instant, ttft: Option<f64>, done: bool }
impl Tee {
    fn push(&mut self, c: &[u8]) {
        if self.ttft.is_none() { self.ttft = Some(self.t0.elapsed().as_secs_f64() * 1e3); }
        self.events += c.windows(5).filter(|w| *w == b"data:").count();
        self.tail.extend_from_slice(c);
        if self.tail.len() > 2 * TAIL { let cut = self.tail.len() - TAIL; self.tail.drain(..cut); }
    }
}
impl Drop for Tee {
    fn drop(&mut self) {
        // finalize: find the last usage object in the tail (what relay records as telemetry)
        let mut usage = None;
        for line in self.tail.split(|b| *b == b'\n') {
            if let Some(p) = line.strip_prefix(b"data: ") {
                if p.windows(7).any(|w| w == b"\"usage\"") {
                    if let Ok(v) = serde_json::from_slice::<serde_json::Value>(p) {
                        if !v["usage"].is_null() { usage = Some(v["usage"]["total_tokens"].as_u64()); }
                    }
                }
            }
        }
        std::hint::black_box((usage, self.events, self.ttft, self.done));
    }
}

fn full(b: impl Into<Bytes>) -> B { Full::new(b.into()).map_err(|n| match n {}).boxed() }

async fn handle(req: Request<Incoming>, client: Client<HttpConnector, Full<Bytes>>, up: Rc<String>)
    -> Result<Response<B>, hyper::Error> {
    if req.uri().path() == "/health" {
        return Ok(Response::new(full(r#"{"status":"ok"}"#)));
    }
    let t0 = Instant::now();
    let path = req.uri().path().to_string();
    let body = req.into_body().collect().await?.to_bytes();
    let mut v: serde_json::Value = serde_json::from_slice(&body).unwrap_or(serde_json::Value::Null);
    let stream = v["stream"].as_bool().unwrap_or(false);
    if v.is_object() {
        v["model"] = "stub-model".into();
        if stream && v.get("stream_options").is_none() { v["stream_options"] = serde_json::json!({"include_usage": true}); }
    }
    let out = serde_json::to_vec(&v).unwrap();
    let ureq = Request::post(format!("{}{}", up, path))
        .header("content-type", "application/json").body(Full::new(Bytes::from(out))).unwrap();
    let resp = match client.request(ureq).await {
        Ok(r) => r,
        Err(e) => return Ok(Response::builder().status(502).body(full(format!("upstream: {e}"))).unwrap()),
    };
    let (parts, ubody) = resp.into_parts();
    // the tee is dropped (finalized) with the body: at stream end or when the client goes
    let body = TeeBody { inner: ubody, tee: Tee { tail: Vec::new(), events: 0, t0, ttft: None, done: false } };
    let mut r = Response::new(BodyExt::boxed(body));
    *r.status_mut() = parts.status;
    if let Some(ct) = parts.headers.get("content-type") { r.headers_mut().insert("content-type", ct.clone()); }
    Ok(r)
}

struct TeeBody { inner: Incoming, tee: Tee }
impl hyper::body::Body for TeeBody {
    type Data = Bytes; type Error = hyper::Error;
    fn poll_frame(mut self: std::pin::Pin<&mut Self>, cx: &mut std::task::Context<'_>)
        -> std::task::Poll<Option<Result<Frame<Bytes>, hyper::Error>>> {
        let this = &mut *self;
        let r = std::pin::Pin::new(&mut this.inner).poll_frame(cx);
        if let std::task::Poll::Ready(Some(Ok(f))) = &r {
            if let Some(d) = f.data_ref() { this.tee.push(d); }
        }
        if let std::task::Poll::Ready(None) = &r { this.tee.done = true; }
        r
    }
}


fn main() {
    let port: u16 = std::env::var("PORT").ok().and_then(|p| p.parse().ok()).unwrap_or(4299);
    let up = Rc::new(std::env::var("UPSTREAM").unwrap_or("http://127.0.0.1:9199".into()));
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap();
    let local = tokio::task::LocalSet::new();
    local.block_on(&rt, async move {
        let mut conn = HttpConnector::new();
        conn.set_nodelay(true);
        let client: Client<_, Full<Bytes>> = Client::builder(TokioExecutor::new())
            .pool_max_idle_per_host(4096).build(conn);
        let listener = tokio::net::TcpListener::bind(("127.0.0.1", port)).await.unwrap();
        loop {
            let (s, _) = listener.accept().await.unwrap();
            s.set_nodelay(true).ok();
            let (client, up) = (client.clone(), up.clone());
            tokio::task::spawn_local(async move {
                let svc = service_fn(move |r| handle(r, client.clone(), up.clone()));
                let _ = http1::Builder::new().serve_connection(TokioIo::new(s), svc).await;
            });
        }
    });
}
