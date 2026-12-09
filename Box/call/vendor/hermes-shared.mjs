// vendor/hermes-shared-src/json-rpc-channel.ts
var isServerRequestFrame = (frame) => typeof frame.id === "string" && typeof frame.method === "string" && frame.method !== "event";
var JsonRpcGatewayError = class extends Error {
  code;
  data;
  constructor(message, options) {
    super(message);
    this.name = "JsonRpcGatewayError";
    this.code = options?.code;
    this.data = options?.data;
  }
};
var JSON_RPC_METHOD_NOT_FOUND = -32601;
var JSON_RPC_INTERNAL_ERROR = -32603;
var JSON_RPC_SESSION_NOT_SHOWN = 4404;
function jsonRpcErrorFromFrame(raw, fallbackMessage = "Hermes RPC failed") {
  const err = raw && typeof raw === "object" ? raw : {};
  return new JsonRpcGatewayError(typeof err.message === "string" && err.message ? err.message : fallbackMessage, {
    code: typeof err.code === "number" ? err.code : void 0,
    data: err.data
  });
}
var DEFAULT_REQUEST_TIMEOUT_MS = 12e4;
var DEFAULT_HEARTBEAT_INTERVAL_MS = 15e3;
var DEFAULT_HEARTBEAT_DEADLINE_MS = 45e3;
var MAX_OUTSTANDING_PINGS = 8;
var wireDecoder = new TextDecoder();
function wireFrameText(raw) {
  if (typeof raw === "string") {
    return raw;
  }
  if (raw instanceof ArrayBuffer || ArrayBuffer.isView(raw)) {
    return wireDecoder.decode(raw);
  }
  return null;
}
var unrefTimer = (timer) => {
  ;
  timer?.unref?.();
};
var JsonRpcRequestChannel = class {
  nextId = 0;
  pending = /* @__PURE__ */ new Map();
  transport = null;
  heartbeatTimer = null;
  heartbeatSequence = 0;
  outstandingPings = /* @__PURE__ */ new Set();
  lastLivenessAt = 0;
  /** The bound generation's backend counts `decline` as one client abstaining (see `ServerRequest.decline`). */
  backendCountsDeclines = false;
  requestHandlers = [];
  options;
  constructor(options = {}) {
    this.options = {
      createRequestId: options.createRequestId ?? ((nextId) => `${options.requestIdPrefix ?? "r"}${nextId}`),
      heartbeatDeadlineMs: options.heartbeatDeadlineMs ?? DEFAULT_HEARTBEAT_DEADLINE_MS,
      heartbeatIntervalMs: options.heartbeatIntervalMs ?? DEFAULT_HEARTBEAT_INTERVAL_MS,
      heartbeatLiveness: options.heartbeatLiveness ?? "response",
      onEvent: options.onEvent,
      onHeartbeatFailure: options.onHeartbeatFailure,
      onRequestHandlerError: options.onRequestHandlerError,
      onUnhandledRequest: options.onUnhandledRequest,
      requestIdPrefix: options.requestIdPrefix ?? "r",
      requestTimeoutMs: options.requestTimeoutMs ?? DEFAULT_REQUEST_TIMEOUT_MS,
      unrefTimers: options.unrefTimers ?? false
    };
  }
  get defaultRequestTimeoutMs() {
    return this.options.requestTimeoutMs;
  }
  get connected() {
    return this.transport !== null;
  }
  /** Bind a new connection generation. Any previous generation's heartbeat stops; its pending calls are the owner's to reject. */
  attach(transport) {
    this.stopHeartbeat();
    this.transport = transport;
    this.lastLivenessAt = Date.now();
    this.backendCountsDeclines = false;
  }
  /** Drop the transport and fail every in-flight call with `error`. */
  detach(error) {
    this.stopHeartbeat();
    this.transport = null;
    this.rejectAllPending(error);
  }
  /** True while `transport` is the bound generation (owners gate stale socket callbacks on this). */
  owns(transport) {
    return this.transport === transport;
  }
  request(method, params = {}, timeoutMs = this.options.requestTimeoutMs, signal, notConnectedError = () => new Error("gateway not connected")) {
    const transport = this.transport;
    if (!transport) {
      return Promise.reject(notConnectedError());
    }
    if (signal?.aborted) {
      return Promise.reject(new DOMException("Aborted", "AbortError"));
    }
    const id = this.options.createRequestId(++this.nextId);
    return new Promise((resolve, reject) => {
      let onAbort;
      const detachAbort = () => {
        if (onAbort && signal) {
          signal.removeEventListener("abort", onAbort);
        }
      };
      const pending = {
        resolve: (value) => {
          detachAbort();
          resolve(value);
        },
        reject: (error) => {
          detachAbort();
          reject(error);
        }
      };
      if (timeoutMs > 0) {
        pending.timer = setTimeout(() => {
          if (this.pending.delete(id)) {
            detachAbort();
            const seconds = Math.round(timeoutMs / 1e3);
            reject(new Error(`request timed out after ${seconds}s: ${method}`));
          }
        }, timeoutMs);
        if (this.options.unrefTimers) {
          unrefTimer(pending.timer);
        }
      }
      if (signal) {
        onAbort = () => {
          this.clearPending(id);
          detachAbort();
          reject(new DOMException("Aborted", "AbortError"));
        };
        signal.addEventListener("abort", onAbort, { once: true });
      }
      this.pending.set(id, pending);
      try {
        transport.send(JSON.stringify({ jsonrpc: "2.0", id, method, params }));
      } catch (error) {
        this.clearPending(id);
        detachAbort();
        reject(error instanceof Error ? error : new Error(String(error)));
      }
    });
  }
  /**
   * Register a handler for server→client requests (clarify, approval, sudo,
   * …). Handlers are tried in registration order until one accepts (returns
   * anything but `false`); an unhandled request is answered `-32601` so the
   * backend never waits out its deadline against a client that cannot answer.
   */
  onRequest(handler) {
    this.requestHandlers.push(handler);
    return () => {
      const index = this.requestHandlers.indexOf(handler);
      if (index >= 0) {
        this.requestHandlers.splice(index, 1);
      }
    };
  }
  /**
   * Deliver a server request to the handlers. Live frames arrive through
   * `handleFrame`; owners call this directly for `open_requests` returned by a
   * reconnect replay (`replayed: true`) so an unanswered question survives a
   * dropped socket.
   */
  deliverRequest(id, method, params, replayed = false) {
    let settled = false;
    const send = (frame) => {
      if (settled) {
        return;
      }
      settled = true;
      try {
        this.transport?.send(JSON.stringify({ jsonrpc: "2.0", id, ...frame }));
      } catch {
      }
    };
    const request = {
      id,
      method,
      params,
      replayed,
      respond: (result) => send({ result }),
      fail: (code, message) => send({ error: { code, message } }),
      decline: (message) => {
        if (this.backendCountsDeclines) {
          send({ error: { code: JSON_RPC_SESSION_NOT_SHOWN, message } });
        }
      }
    };
    for (const handler of this.requestHandlers) {
      let accepted;
      try {
        accepted = handler(request);
      } catch (error) {
        request.fail(JSON_RPC_INTERNAL_ERROR, `server request handler crashed: ${method}`);
        this.options.onRequestHandlerError?.(error instanceof Error ? error : new Error(String(error)), {
          id,
          method,
          params
        });
        return false;
      }
      if (accepted !== false) {
        return true;
      }
    }
    request.fail(JSON_RPC_METHOD_NOT_FOUND, `no handler for server request: ${method}`);
    this.options.onUnhandledRequest?.({ id, method, params });
    return false;
  }
  deliverOpenRequests(result) {
    const open = result?.open_requests;
    if (!Array.isArray(open)) {
      return;
    }
    for (const entry of open) {
      if (typeof entry?.id === "string" && typeof entry.method === "string") {
        const params = entry.params && typeof entry.params === "object" ? entry.params : {};
        this.deliverRequest(entry.id, entry.method, params, true);
      }
    }
  }
  /**
   * Route one inbound frame: a response settles its pending call, an
   * `event` notification reaches `onEvent`, a server→client request reaches
   * the `onRequest` handlers. Returns the decoded frame so the owner can act
   * on it too (mirror it, record seq, …) or `null` when the text was not
   * JSON or not a JSON object (`null`, a scalar).
   */
  handleFrame(text) {
    let frame;
    try {
      frame = JSON.parse(text);
    } catch {
      return null;
    }
    if (!frame || typeof frame !== "object") {
      return null;
    }
    if (this.options.heartbeatLiveness === "any-inbound") {
      this.lastLivenessAt = Date.now();
    }
    if (isServerRequestFrame(frame)) {
      const params = frame.params && typeof frame.params === "object" ? frame.params : {};
      this.deliverRequest(frame.id, frame.method, params);
      return frame;
    }
    if (frame.id !== void 0 && frame.id !== null) {
      if (typeof frame.id === "string" && this.outstandingPings.delete(frame.id)) {
        this.lastLivenessAt = Date.now();
        return frame;
      }
      const call = this.pending.get(frame.id);
      if (call) {
        this.lastLivenessAt = Date.now();
        this.clearPending(frame.id);
        if (frame.error) {
          call.reject(jsonRpcErrorFromFrame(frame.error));
        } else {
          this.deliverOpenRequests(frame.result);
          call.resolve(frame.result);
        }
      }
      return frame;
    }
    if (frame.method === "event" && frame.params && typeof frame.params.type === "string") {
      if (frame.params.type === "gateway.ready") {
        this.advertiseCapabilities();
      }
      this.options.onEvent?.(frame.params);
    }
    return frame;
  }
  /**
   * Tell the backend, once per connection generation, that this client answers
   * server→client requests (a handler result or `-32601`). Without it a
   * backend treats a WebSocket client as a build that predates server requests
   * and fails every clarify/approval/… for it immediately instead of stalling
   * the agent for the full deadline. An older backend answers `-32601` here;
   * that is ignored.
   */
  advertiseCapabilities() {
    const transport = this.transport;
    this.request("client.capabilities", { server_requests: true }).then((result) => {
      if (this.transport === transport) {
        this.backendCountsDeclines = result?.declines_not_shown === true;
      }
    }).catch(() => void 0);
  }
  /**
   * Begin the `gateway.ping` keepalive on the bound transport. Only call when
   * `gateway.ready.heartbeat` advertised support — an older backend would
   * answer with -32601 and never count as alive. What counts as liveness is
   * `heartbeatLiveness`; a full deadline without it drops the transport.
   */
  startHeartbeat() {
    this.stopHeartbeat();
    this.lastLivenessAt = Date.now();
    const transport = this.transport;
    if (!transport || this.options.heartbeatIntervalMs <= 0 || this.options.heartbeatDeadlineMs <= 0) {
      return;
    }
    this.heartbeatTimer = setInterval(() => {
      if (this.transport !== transport) {
        return;
      }
      if (Date.now() - this.lastLivenessAt >= this.options.heartbeatDeadlineMs) {
        this.failHeartbeat(new Error("WebSocket heartbeat acknowledgement timed out"));
        return;
      }
      const id = `heartbeat-${++this.heartbeatSequence}`;
      this.outstandingPings.add(id);
      if (this.outstandingPings.size > MAX_OUTSTANDING_PINGS) {
        this.outstandingPings.delete(this.outstandingPings.values().next().value);
      }
      try {
        transport.send(JSON.stringify({ jsonrpc: "2.0", id, method: "gateway.ping", params: {} }));
      } catch (error) {
        this.failHeartbeat(error instanceof Error ? error : new Error(String(error)));
      }
    }, this.options.heartbeatIntervalMs);
    if (this.options.unrefTimers) {
      unrefTimer(this.heartbeatTimer);
    }
  }
  stopHeartbeat() {
    this.outstandingPings.clear();
    if (this.heartbeatTimer !== null) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }
  failHeartbeat(error) {
    this.stopHeartbeat();
    this.options.onHeartbeatFailure?.(error);
  }
  clearPending(id) {
    const call = this.pending.get(id);
    if (call?.timer) {
      clearTimeout(call.timer);
    }
    this.pending.delete(id);
  }
  rejectAllPending(error) {
    for (const [id, call] of this.pending) {
      if (call.timer) {
        clearTimeout(call.timer);
      }
      this.pending.delete(id);
      call.reject(error);
    }
  }
};

// vendor/hermes-shared-src/json-rpc-gateway.ts
var ANY = "*";
var DEFAULT_REQUEST_TIMEOUT_MS2 = 12e4;
var isGatewayReady = (event) => event.type === "gateway.ready";
var REPLAY_REQUEST_TIMEOUT_MS = 1e4;
var DEFAULT_CONNECT_TIMEOUT_MS = 15e3;
function isGatewayWebSocketUrl(value) {
  if (typeof value !== "string") {
    return false;
  }
  try {
    const protocol = new URL(value).protocol;
    return protocol === "ws:" || protocol === "wss:";
  } catch {
    return false;
  }
}
var GatewayEventHub = class {
  handlers = /* @__PURE__ */ new Map();
  on(type, handler) {
    let set = this.handlers.get(type);
    if (!set) {
      set = /* @__PURE__ */ new Set();
      this.handlers.set(type, set);
    }
    set.add(handler);
    return () => set?.delete(handler);
  }
  onAny(handler) {
    return this.on(ANY, handler);
  }
  dispatch(event) {
    for (const handler of this.handlers.get(event.type) ?? []) {
      handler(event);
    }
    for (const handler of this.handlers.get(ANY) ?? []) {
      handler(event);
    }
  }
};
var socketTransport = (socket) => ({ send: (text) => socket.send(text) });
var JsonRpcGatewayClient = class {
  socket = null;
  state = "idle";
  channel;
  events = new GatewayEventHub();
  /** Last observed event seq per session_id — drives lossless reconnect replay. */
  lastSeenSeq = /* @__PURE__ */ new Map();
  /** Invalidates an interrupted replay so its async cleanup cannot own a replacement socket. */
  replayGeneration = 0;
  /**
   * While a replay fetch is in flight, live seq'd frames for the sessions
   * being replayed are parked here instead of dispatching immediately.
   * Without this hold, a live frame racing the replay response is dispatched
   * twice (once live, once when the replay returns the same seq) or, worse,
   * advances the watermark so the gap events the replay carries get skipped.
   */
  replayHold = null;
  /**
   * Server process identity for the replay contract (from gateway.ready /
   * session.events.since). Seq counters are in-process on the backend, so a
   * restart resets them while we still hold high watermarks — without this
   * check events_since(sid, 97) returns [] + truncated=false forever and we
   * silently believe nothing was missed.
   */
  replayEpoch = null;
  stateHandlers = /* @__PURE__ */ new Set();
  options;
  constructor(options = {}) {
    this.options = {
      closedErrorMessage: options.closedErrorMessage ?? "WebSocket closed",
      connectErrorMessage: options.connectErrorMessage ?? "WebSocket connection failed",
      connectTimeoutMs: options.connectTimeoutMs ?? DEFAULT_CONNECT_TIMEOUT_MS,
      createRequestId: options.createRequestId ?? ((nextId) => `${options.requestIdPrefix ?? "r"}${nextId}`),
      heartbeatDeadlineMs: options.heartbeatDeadlineMs ?? DEFAULT_HEARTBEAT_DEADLINE_MS,
      heartbeatIntervalMs: options.heartbeatIntervalMs ?? DEFAULT_HEARTBEAT_INTERVAL_MS,
      notConnectedErrorMessage: options.notConnectedErrorMessage ?? "gateway not connected",
      onSocketClose: options.onSocketClose ?? (() => false),
      replay: options.replay ?? true,
      requestIdPrefix: options.requestIdPrefix ?? "r",
      onRequestHandlerError: options.onRequestHandlerError,
      onUnhandledRequest: options.onUnhandledRequest,
      requestTimeoutMs: options.requestTimeoutMs ?? DEFAULT_REQUEST_TIMEOUT_MS2,
      socketFactory: options.socketFactory
    };
    this.channel = new JsonRpcRequestChannel({
      createRequestId: this.options.createRequestId,
      heartbeatDeadlineMs: this.options.heartbeatDeadlineMs,
      heartbeatIntervalMs: this.options.heartbeatIntervalMs,
      // Desktop/web and the TUI alike count any inbound frame as liveness
      // (#115251): streamed deltas are life; only a silent drop trips the
      // deadline.
      heartbeatLiveness: "any-inbound",
      onEvent: (event) => this.handleEvent(event),
      onHeartbeatFailure: (error) => this.invalidate(error.message),
      onRequestHandlerError: this.options.onRequestHandlerError,
      onUnhandledRequest: this.options.onUnhandledRequest,
      requestTimeoutMs: this.options.requestTimeoutMs
    });
  }
  get connectionState() {
    return this.state;
  }
  async connect(wsUrl) {
    const invalidUrl = () => {
      const got = typeof wsUrl === "string" ? JSON.stringify(wsUrl) : `type "${typeof wsUrl}"`;
      return new Error(`gateway connect() requires a ws:// or wss:// URL string, got ${got}`);
    };
    if (!isGatewayWebSocketUrl(wsUrl)) {
      throw invalidUrl();
    }
    if (this.socket && this.socket.readyState === WebSocket.OPEN || this.state === "connecting") {
      return;
    }
    this.setState("connecting");
    const socket = this.options.socketFactory?.(wsUrl) ?? new WebSocket(wsUrl);
    const transport = socketTransport(socket);
    this.socket = socket;
    this.channel.stopHeartbeat();
    socket.addEventListener("message", (message) => {
      if (this.socket !== socket) {
        return;
      }
      const text = wireFrameText(message.data);
      if (text !== null) {
        this.channel.handleFrame(text);
      }
    });
    socket.addEventListener("close", (event) => {
      if (this.socket !== socket) {
        return;
      }
      if (this.options.onSocketClose(event)) {
        return;
      }
      this.dropSocket(new Error(this.options.closedErrorMessage));
    });
    await new Promise((resolve, reject) => {
      let settled = false;
      let timer;
      const cleanup = () => {
        if (timer !== void 0) {
          clearTimeout(timer);
        }
        socket.removeEventListener("open", onOpen);
        socket.removeEventListener("error", onError);
        socket.removeEventListener("close", onClose);
      };
      const onOpen = () => {
        if (settled || this.socket !== socket) {
          return;
        }
        settled = true;
        cleanup();
        this.channel.attach(transport);
        this.fetchReplay();
        this.setState("open");
        resolve();
      };
      const onError = () => {
        if (settled || this.socket !== socket) {
          return;
        }
        settled = true;
        cleanup();
        this.setState("error");
        reject(this.connectFailure("WebSocket error before open"));
      };
      const onClose = (event) => {
        if (settled) {
          return;
        }
        settled = true;
        cleanup();
        if (this.socket === socket) {
          this.socket = null;
          this.setState("error");
        }
        reject(
          this.connectFailure(
            `WebSocket closed during handshake: code ${event.code}${event.reason ? ` ${event.reason}` : ""}`
          )
        );
      };
      socket.addEventListener("open", onOpen, { once: true });
      socket.addEventListener("error", onError, { once: true });
      socket.addEventListener("close", onClose, { once: true });
      if (this.options.connectTimeoutMs > 0) {
        timer = setTimeout(() => {
          if (settled) {
            return;
          }
          settled = true;
          cleanup();
          if (this.socket === socket) {
            try {
              socket.close();
            } catch {
            }
            this.socket = null;
            this.setState("error");
          }
          reject(this.connectFailure(`no WebSocket open within ${this.options.connectTimeoutMs} ms`));
        }, this.options.connectTimeoutMs);
      }
    });
  }
  connectFailure(detail) {
    return new Error(`${this.options.connectErrorMessage} (${detail})`);
  }
  close() {
    this.invalidate();
  }
  /**
   * Invalidate the current socket generation after an ambiguous transport
   * outcome. The outer connection owner decides whether/when to reconnect.
   */
  invalidate(message = this.options.closedErrorMessage) {
    const socket = this.socket;
    if (!socket) {
      return;
    }
    this.dropSocket(new Error(message));
    try {
      socket.close();
    } catch {
    }
  }
  on(type, handler) {
    return this.events.on(type, handler);
  }
  onAny(handler) {
    return this.events.onAny(handler);
  }
  onEvent(handler) {
    return this.onAny(handler);
  }
  /**
   * Server→client requests (clarify, approval, sudo, …). Live frames and
   * `open_requests` re-delivered after a reconnect both arrive here; the
   * latter carry `replayed: true`.
   */
  onRequest(handler) {
    return this.channel.onRequest(handler);
  }
  onState(handler) {
    this.stateHandlers.add(handler);
    handler(this.state);
    return () => this.stateHandlers.delete(handler);
  }
  request(method, params = {}, timeoutMs = this.options.requestTimeoutMs, signal) {
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN) {
      return Promise.reject(new Error(this.options.notConnectedErrorMessage));
    }
    return this.channel.request(
      method,
      params,
      timeoutMs,
      signal,
      () => new Error(this.options.notConnectedErrorMessage)
    );
  }
  handleEvent(event) {
    if (isGatewayReady(event)) {
      if (event.payload?.heartbeat === true) {
        this.channel.startHeartbeat();
      }
      const epoch = event.payload?.replay_epoch;
      if (typeof epoch === "string" && epoch) {
        this.adoptReplayEpoch(epoch);
      }
    }
    const sid = event.session_id;
    const seqValue = event.seq;
    if (this.replayHold && sid && typeof seqValue === "number" && this.replayHold.has(sid)) {
      this.replayHold.get(sid)?.events.push(event);
      return;
    }
    this.recordSeq(event);
    this.dispatchEvent(event);
  }
  /**
   * Track each session's last observed event seq. Events without a seq
   * (legacy backend, session-less globals) leave the map untouched.
   */
  recordSeq(event) {
    const sid = event.session_id;
    const seq = event.seq;
    if (!sid || typeof seq !== "number" || !Number.isFinite(seq)) {
      return;
    }
    const prev = this.lastSeenSeq.get(sid) ?? 0;
    if (seq > prev) {
      this.lastSeenSeq.set(sid, seq);
    }
  }
  /** Test/telemetry hook: current last-seen seq map snapshot. */
  getSeqWatermarks() {
    return Object.fromEntries(this.lastSeenSeq);
  }
  /**
   * Wait for this session's reconnect replay AND parked live frames to dispatch.
   * True includes bounded timeout/unsupported-method fallback and an epoch
   * change on the still-open socket (backend restart: nothing will replay, so
   * REST is authoritative); false means the socket was lost and a pending
   * history read must be abandoned (the next open re-reads).
   * Unobserved sessions and replay-disabled feeds have no barrier.
   */
  sessionReplayBarrier(sessionId) {
    const pending = this.replayHold?.get(sessionId)?.promise;
    if (pending) {
      return pending;
    }
    if (this.options.replay && this.lastSeenSeq.has(sessionId) && this.socket?.readyState !== WebSocket.OPEN) {
      return Promise.resolve(false);
    }
    return void 0;
  }
  /**
   * After a reconnect, ask the gateway to replay every event newer than our
   * per-session watermarks. Replayed frames go through the SAME dispatchEvent
   * path as live frames, gated on seq to avoid dispatching duplicates.
   * Best-effort: failures are swallowed (the next reconnect retries).
   */
  fetchReplay() {
    if (!this.options.replay || this.replayHold || this.lastSeenSeq.size === 0) {
      return;
    }
    const replayGeneration = ++this.replayGeneration;
    const entries = [...this.lastSeenSeq];
    const hold = /* @__PURE__ */ new Map();
    for (const [sid] of entries) {
      let resolve;
      const promise = new Promise((settle) => {
        resolve = settle;
      });
      hold.set(sid, { events: [], promise, resolve });
    }
    this.replayHold = hold;
    for (const [sid, lastSeen] of entries) {
      void this.fetchSessionReplay(sid, lastSeen, replayGeneration);
    }
  }
  async fetchSessionReplay(sid, lastSeen, replayGeneration) {
    if (this.replayGeneration !== replayGeneration) {
      return;
    }
    try {
      const result = await this.request("session.events.since", { session_id: sid, last_seen: lastSeen }, REPLAY_REQUEST_TIMEOUT_MS);
      if (this.replayGeneration !== replayGeneration) {
        return;
      }
      const epoch = result?.epoch;
      if (typeof epoch === "string" && epoch && this.replayEpoch && epoch !== this.replayEpoch) {
        this.adoptReplayEpoch(epoch);
        return;
      }
      if (typeof epoch === "string" && epoch && !this.replayEpoch) {
        this.replayEpoch = epoch;
      }
      if (result?.truncated === true) {
        this.skipTruncatedWindow(sid, result);
        return;
      }
      if (!Array.isArray(result?.events)) {
        return;
      }
      for (const event of result.events) {
        if (this.replayGeneration !== replayGeneration) {
          return;
        }
        if (event?.type) {
          this.dispatchIfNewer({ ...event, replayed: true });
        }
      }
    } catch {
    } finally {
      if (this.replayGeneration === replayGeneration) {
        this.flushReplayHold(sid, replayGeneration);
      }
    }
  }
  /** Advance the watermark past a truncated replay window without dispatching any of it. */
  skipTruncatedWindow(sid, result) {
    const seqs = (Array.isArray(result.events) ? result.events : []).map((event) => event?.seq);
    const head = Math.max(
      this.lastSeenSeq.get(sid) ?? 0,
      ...[result.latest_seq, ...seqs].filter((seq) => typeof seq === "number" && Number.isFinite(seq))
    );
    this.lastSeenSeq.set(sid, head);
  }
  /**
   * Dispatch an event only when its seq advances the session watermark.
   * Seq-less events always dispatch (no ordering contract to violate).
   */
  dispatchIfNewer(event) {
    const sid = event.session_id;
    const seq = event.seq;
    if (sid && typeof seq === "number" && Number.isFinite(seq)) {
      const prev = this.lastSeenSeq.get(sid) ?? 0;
      if (seq <= prev) {
        return;
      }
      this.lastSeenSeq.set(sid, seq);
    }
    this.dispatchEvent(event);
  }
  /**
   * Record the server's replay epoch; on change (backend restart) the old
   * seq watermarks describe a numbering that no longer exists — clear them
   * so the next reconnect doesn't silently believe it missed nothing.
   */
  adoptReplayEpoch(epoch) {
    if (this.replayEpoch === epoch) {
      return;
    }
    const changed = this.replayEpoch !== null;
    this.replayEpoch = epoch;
    if (changed) {
      this.lastSeenSeq.clear();
      const hold = this.cancelReplay(true);
      const generation = this.replayGeneration;
      for (const replay of hold?.values() ?? []) {
        for (const event of replay.events) {
          if (this.replayGeneration !== generation) {
            return;
          }
          this.dispatchIfNewer({ ...event, replayed: true });
        }
      }
    }
  }
  /** Release frames parked during a replay fetch, seq-gated against dupes. */
  flushReplayHold(sid, generation) {
    const replay = this.replayHold?.get(sid);
    if (!replay) {
      return;
    }
    while (this.replayGeneration === generation && replay.events.length) {
      this.dispatchIfNewer({ ...replay.events.shift(), replayed: true });
    }
    if (this.replayGeneration !== generation) {
      return;
    }
    this.replayHold?.delete(sid);
    if (this.replayHold?.size === 0) {
      this.replayHold = null;
    }
    replay.resolve(true);
  }
  cancelReplay(readsMayProceed) {
    const hold = this.replayHold;
    this.replayGeneration += 1;
    this.replayHold = null;
    for (const replay of hold?.values() ?? []) {
      replay.resolve(readsMayProceed);
    }
    return hold;
  }
  /** Forget the current socket generation, fail its calls, and go 'closed'. */
  dropSocket(error) {
    this.cancelReplay(false);
    this.socket = null;
    this.channel.detach(error);
    this.setState("closed");
  }
  dispatchEvent(event) {
    this.events.dispatch(this.replayEpoch ? { ...event, replayEpoch: this.replayEpoch } : event);
  }
  setState(state) {
    if (this.state === state) {
      return;
    }
    this.state = state;
    for (const handler of this.stateHandlers) {
      handler(state);
    }
  }
};

// vendor/hermes-shared-src/websocket-url.ts
function readWindowLocation() {
  if (typeof window === "undefined") {
    return { host: "", protocol: "http:" };
  }
  return { host: window.location.host, protocol: window.location.protocol };
}
function normalizeBasePath(basePath) {
  if (!basePath) {
    return "";
  }
  const withLead = basePath.startsWith("/") ? basePath : `/${basePath}`;
  return withLead.replace(/\/+$/, "");
}
function normalizeEndpointPath(path) {
  return path.startsWith("/") ? path : `/${path}`;
}
function buildHermesWebSocketUrl(options) {
  const loc = readWindowLocation();
  const protocol = options.protocol ?? loc.protocol;
  const host = options.host ?? loc.host;
  const wsScheme = protocol === "https:" || protocol === "wss:" ? "wss:" : "ws:";
  const qs = new URLSearchParams(options.params ?? {});
  if (options.authParam) {
    const [name, value] = options.authParam;
    qs.set(name, value);
  }
  const query = qs.toString();
  const suffix = query ? `?${query}` : "";
  return `${wsScheme}//${host}${normalizeBasePath(options.basePath)}${normalizeEndpointPath(options.path)}${suffix}`;
}
export {
  JsonRpcGatewayClient,
  JsonRpcRequestChannel,
  buildHermesWebSocketUrl,
  isGatewayWebSocketUrl
};
