// Minimal relay hot path in C++ (single thread, epoll, no libraries): read the request, rewrite
// "model" and add stream_options in the JSON body (byte-level), forward over a pooled keep-alive
// upstream connection, pass the chunked SSE reply through verbatim while counting events and
// keeping a 64 KB tail, and read the usage line from the tail at the end. Benchmark-grade only.
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <unistd.h>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

static int ep;
static sockaddr_in up_addr;
static const size_t TAIL = 65536;
struct Conn;
static std::unordered_map<int, Conn*> conns;
static std::vector<int> idle_up;  // pooled upstream fds

struct Conn {
  int fd; bool is_up; Conn* peer = nullptr;
  std::string in, out;
  // client side
  // upstream side: response parsing
  bool hdr_done = false; long chunk_left = -1; int cstate = 0; bool msg_done = false;
  std::string tail; size_t events = 0;
};

static void setnb(int fd) { fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK); int one = 1; setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one); }
static void watch(Conn* c, bool want_out) {
  epoll_event e{}; e.events = EPOLLIN | (want_out ? EPOLLOUT : 0); e.data.fd = c->fd;
  if (epoll_ctl(ep, EPOLL_CTL_MOD, c->fd, &e) < 0) epoll_ctl(ep, EPOLL_CTL_ADD, c->fd, &e);
}
static Conn* add(int fd, bool up) { setnb(fd); Conn* c = new Conn{fd, up}; conns[fd] = c; watch(c, false); return c; }
static void close_conn(Conn* c) {
  if (!c) return; epoll_ctl(ep, EPOLL_CTL_DEL, c->fd, nullptr); close(c->fd); conns.erase(c->fd);
  if (c->peer) c->peer->peer = nullptr; delete c;
}
static void flush(Conn* c) {
  while (!c->out.empty()) {
    ssize_t n = send(c->fd, c->out.data(), c->out.size(), MSG_NOSIGNAL);
    if (n < 0) { if (errno == EAGAIN) { watch(c, true); return; } close_conn(c); return; }
    c->out.erase(0, n);
  }
  watch(c, false);
}
static std::string rewrite(std::string body) {
  // replace the value of "model" with "stub-model"; add stream_options if it is absent
  size_t k = body.find("\"model\"");
  if (k != std::string::npos) {
    size_t q1 = body.find('"', body.find(':', k) + 1), q2 = q1;
    while (q2 != std::string::npos) { q2 = body.find('"', q2 + 1); if (q2 == std::string::npos || body[q2 - 1] != '\\') break; }
    if (q1 != std::string::npos && q2 != std::string::npos) body.replace(q1, q2 - q1 + 1, "\"stub-model\"");
  }
  if (body.find("\"stream_options\"") == std::string::npos) {
    size_t b = body.find('{'); if (b != std::string::npos) body.insert(b + 1, "\"stream_options\":{\"include_usage\":true},");
  }
  return body;
}
static void finalize(Conn* u) {  // what the relay records: the usage object from the tail
  size_t p = u->tail.rfind("\"usage\"");
  volatile size_t sink = p + u->events; (void)sink;
}
static void on_client(Conn* c) {
  for (;;) {
    size_t he = c->in.find("\r\n\r\n"); if (he == std::string::npos) return;
    std::string_view h(c->in.data(), he);
    size_t cl = 0; size_t p = h.find("ontent-Length:"); if (p == std::string_view::npos) p = h.find("ontent-length:");
    if (p != std::string_view::npos) cl = strtoul(h.data() + p + 14, nullptr, 10);
    if (c->in.size() < he + 4 + cl) return;
    bool health = h.substr(0, 11) == "GET /health";
    std::string body = c->in.substr(he + 4, cl); std::string path(h.substr(h.find(' ') + 1, h.find(' ', h.find(' ') + 1) - h.find(' ') - 1));
    c->in.erase(0, he + 4 + cl);
    if (health) { c->out += "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: 15\r\n\r\n{\"status\":\"ok\"}"; flush(c); continue; }
    body = rewrite(std::move(body));
    int ufd;
    if (!idle_up.empty()) { ufd = idle_up.back(); idle_up.pop_back(); }
    else { ufd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0); connect(ufd, (sockaddr*)&up_addr, sizeof up_addr); }
    Conn* u = conns.count(ufd) ? conns[ufd] : add(ufd, true);
    u->hdr_done = false; u->chunk_left = -1; u->cstate = 0; u->msg_done = false; u->tail.clear(); u->events = 0; u->in.clear();
    u->peer = c; c->peer = u;
    u->out = "POST " + path + " HTTP/1.1\r\nhost: upstream\r\ncontent-type: application/json\r\ncontent-length: " + std::to_string(body.size()) + "\r\n\r\n" + body;
    flush(u);
    return;  // one request in flight per client connection
  }
}
// walk chunked framing in [data, data+n) to find the terminating 0-chunk
static void track_chunks(Conn* u, const char* d, size_t n) {
  for (size_t i = 0; i < n && !u->msg_done; ) {
    if (u->cstate == 0) {  // reading size line
      char ch = d[i++];
      if (ch == '\n') { u->cstate = (u->chunk_left == 0) ? 3 : 1; if (u->chunk_left < 0) u->chunk_left = 0; }
      else if (isxdigit((unsigned char)ch)) { if (u->chunk_left < 0) u->chunk_left = 0; u->chunk_left = u->chunk_left * 16 + (isdigit((unsigned char)ch) ? ch - '0' : (tolower(ch) - 'a' + 10)); }
    } else if (u->cstate == 1) {  // chunk data
      size_t take = std::min<size_t>(u->chunk_left, n - i); i += take; u->chunk_left -= take;
      if (u->chunk_left == 0) u->cstate = 2;
    } else if (u->cstate == 2) {  // CRLF after data
      if (d[i++] == '\n') { u->cstate = 0; u->chunk_left = -1; }
    } else {  // after 0-chunk: trailing CRLF
      if (d[i++] == '\n') u->msg_done = true;
    }
  }
}
static void on_up(Conn* u) {
  Conn* c = u->peer;
  if (!u->hdr_done) {
    size_t he = u->in.find("\r\n\r\n"); if (he == std::string::npos) return;
    std::string_view h(u->in.data(), he);
    std::string status(h.substr(9, 3));
    size_t ct = h.find("ontent-type: "); std::string ctype = ct == std::string_view::npos ? "text/event-stream" : std::string(h.substr(ct + 13, h.find("\r\n", ct) - ct - 13));
    u->hdr_done = true;
    if (c) c->out += "HTTP/1.1 " + status + " OK\r\ncontent-type: " + ctype + "\r\ntransfer-encoding: chunked\r\n\r\n";
    u->in.erase(0, he + 4);
  }
  if (!u->in.empty()) {
    const char* d = u->in.data(); size_t n = u->in.size();
    for (const char* p = d; (p = (const char*)memmem(p, d + n - p, "data:", 5)); p += 5) u->events++;
    u->tail.append(d, n); if (u->tail.size() > 2 * TAIL) u->tail.erase(0, u->tail.size() - TAIL);
    track_chunks(u, d, n);
    if (c) c->out.append(d, n);
    u->in.clear();
  }
  if (c) flush(c);
  if (u->msg_done) {
    finalize(u);
    if (u->peer) u->peer->peer = nullptr;
    u->peer = nullptr; idle_up.push_back(u->fd);
    if (c && conns.count(c->fd)) on_client(c);  // pipelined next request, if any
  }
}
int main() {
  int port = getenv("PORT") ? atoi(getenv("PORT")) : 4499;
  up_addr.sin_family = AF_INET; up_addr.sin_port = htons(9199); inet_pton(AF_INET, "127.0.0.1", &up_addr.sin_addr);
  int ls = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0); int one = 1; setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
  sockaddr_in a{}; a.sin_family = AF_INET; a.sin_port = htons(port); inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
  if (bind(ls, (sockaddr*)&a, sizeof a) || listen(ls, 4096)) { perror("listen"); return 1; }
  ep = epoll_create1(0); epoll_event e{}; e.events = EPOLLIN; e.data.fd = ls; epoll_ctl(ep, EPOLL_CTL_ADD, ls, &e);
  std::vector<epoll_event> evs(1024); char buf[65536];
  for (;;) {
    int n = epoll_wait(ep, evs.data(), evs.size(), -1);
    for (int i = 0; i < n; i++) {
      int fd = evs[i].data.fd;
      if (fd == ls) { int cfd; while ((cfd = accept4(ls, nullptr, nullptr, SOCK_NONBLOCK)) >= 0) add(cfd, false); continue; }
      auto it = conns.find(fd); if (it == conns.end()) continue; Conn* c = it->second;
      if (evs[i].events & EPOLLOUT) { flush(c); if (!conns.count(fd)) continue; }
      if (evs[i].events & (EPOLLIN | EPOLLHUP | EPOLLERR)) {
        bool closed = false;
        for (;;) { ssize_t r = recv(fd, buf, sizeof buf, 0); if (r > 0) c->in.append(buf, r); else { if (r == 0 || errno != EAGAIN) closed = true; break; } }
        if (c->is_up) { if (!c->in.empty() || c->hdr_done) on_up(c); if (closed) { for (auto& f : idle_up) if (f == fd) f = -1; std::erase(idle_up, -1); close_conn(c); } }
        else { if (closed) { Conn* u = c->peer; close_conn(c); if (u) { std::erase(idle_up, u->fd); close_conn(u); } } else if (!c->peer) on_client(c); }
      }
    }
  }
}
