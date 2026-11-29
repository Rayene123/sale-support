// The life of one chat turn, kept apart from the DOM so it can be tested.
//
// A turn starts with the shopper's message, pauses whenever the backend needs
// a page read (the browser does it, then the turn resumes), and ends with a
// reply, an error, or Stop. Only one turn runs at a time; the backend decides
// whether a turn is still running, and the run list keeps turns only.

export const MAX_RUNS = 12;

export class TurnFlow {
  /**
   * @param {object} deps
   * @param {(type: string, data?: object) => Promise<any>} deps.call  extension request
   * @param {{get: Function, set: Function, remove: Function}} deps.storage
   * @param {object} deps.ui  callbacks: started, progress, finished, failed, idle
   * @param {() => number} [deps.now]
   */
  constructor({ call, storage, ui, now = () => Date.now() }) {
    this.call = call;
    this.storage = storage;
    this.ui = ui;
    this.now = now;
    this.running = false;
    this.turnId = null;
    this.lastTurn = null;
    this.stopped = false;
    this.startedAt = 0;
    this.runs = [];
  }

  async load() {
    const saved = await this.storage.get(["recentRuns", "lastTurn"]);
    this.runs = (saved.recentRuns || []).filter(run => run.kind === "turn").slice(0, MAX_RUNS);
    this.lastTurn = saved.lastTurn || null;
  }

  /** Forget the chat context: the next message starts a new request. */
  async reset() {
    this.lastTurn = null;
    await this.storage.remove(["lastTurn", "lastTurnAt", "activeTurn"]);
  }

  async remember(turnId, label) {
    if (!turnId || this.runs.some(run => run.id === turnId)) return;
    this.runs = [{ id: turnId, kind: "turn", label: label.slice(0, 90), at: this.now() }, ...this.runs].slice(0, MAX_RUNS);
    await this.storage.set({ recentRuns: this.runs });
  }

  /** Send a message. Returns false when a turn is already running. */
  async send(text) {
    const message = String(text || "").trim();
    if (!message || this.running) return false;
    this.begin();
    this.ui.started(message);
    try {
      // A new message never carries a case id: it starts its own turn.
      const turn = await this.call("chat", { text: message, turnId: this.lastTurn });
      await this.track(turn.turn_id, message);
      const done = await this.drive(turn);
      await this.complete(done, message);
    } catch (error) {
      if (!this.stopped) this.ui.failed(message, error);
    } finally {
      await this.end();
    }
    return true;
  }

  /** Stop the running turn on the backend; the reply shown is the backend's. */
  async stop() {
    if (!this.running || !this.turnId || this.stopped) return;
    this.stopped = true;
    try {
      const turn = await this.call("stopTurn", { turnId: this.turnId });
      this.ui.finished(turn, { stopped: true, seconds: this.seconds() });
    } catch (error) {
      this.ui.failed(null, error);
    }
  }

  /** After the panel reopens: continue a turn only if the backend says it runs. */
  async resume() {
    const { activeTurn } = await this.storage.get(["activeTurn"]);
    if (!activeTurn || this.running) return false;
    let turn;
    try {
      turn = await this.call("turn", { turnId: activeTurn });
    } catch {
      await this.storage.remove(["activeTurn"]);
      return false;
    }
    if (!turn.pending) {
      await this.storage.remove(["activeTurn"]);
      return false;
    }
    this.begin();
    this.turnId = activeTurn;
    this.ui.started(null);
    try {
      await this.complete(await this.drive(turn), null);
    } catch (error) {
      if (!this.stopped) this.ui.failed(null, error);
    } finally {
      await this.end();
    }
    return true;
  }

  begin() {
    this.running = true;
    this.stopped = false;
    this.startedAt = this.now();
  }

  async track(turnId, label) {
    this.turnId = turnId;
    this.lastTurn = turnId;
    await this.storage.set({ activeTurn: turnId, lastTurn: turnId, lastTurnAt: this.now() });
    await this.remember(turnId, label);
  }

  /** Read every page the turn asks for, then hand the result back to it. */
  async drive(turn) {
    let current = turn;
    while (current.pending === "case" && current.case && !this.stopped) {
      this.ui.progress(current.events || [], this.seconds());
      let page = current.case;
      while (page.pending?.kind === "page" && !this.stopped) {
        page = await this.call("step", { id: page.case_id });
      }
      if (this.stopped) break;
      if (page.pending?.kind === "clarification") {
        // The basic pipeline (no local model) asks a question instead.
        return { ...current, pending: null, reply: page.pending.question, answer: { cards: [] } };
      }
      current = await this.call("response", { id: page.case_id, turnId: current.turn_id });
    }
    return current;
  }

  async complete(turn, message) {
    if (this.stopped) return;
    this.ui.finished(turn, { seconds: this.seconds(), label: message });
  }

  async end() {
    this.running = false;
    this.turnId = null;
    await this.storage.remove(["activeTurn"]);
    this.ui.idle();
  }

  seconds() {
    return Math.max(0, Math.round((this.now() - this.startedAt) / 1000));
  }
}
