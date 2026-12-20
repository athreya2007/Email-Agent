import { useEffect, useRef, useState } from "react";
import {
  Bot,
  Check,
  Inbox,
  Mail,
  RefreshCw,
  Send,
  Sparkles,
  Trash2,
} from "lucide-react";

const QUICK_PROMPTS = [
  "Show inbox stats and urgent emails",
  "List all pending reply drafts",
  "Summarize emails needing a reply",
];

async function apiFetch(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || data.error || `Request failed (${res.status})`);
  }
  return data;
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [stats, setStats] = useState({
    total_emails: 0,
    needs_reply: 0,
    pending_drafts: 0,
    sent_drafts: 0,
  });
  const [emails, setEmails] = useState([]);
  const [drafts, setDrafts] = useState([]);
  const [draftEdits, setDraftEdits] = useState({});
  const [activeTab, setActiveTab] = useState("inbox");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [notice, setNotice] = useState(null);
  const [busyAction, setBusyAction] = useState(false);

  const [messages, setMessages] = useState([
    {
      role: "assistant",
      content:
        "Hi! I'm your Auto Email Agent. Ask me to summarize your inbox, check urgent threads, or manage reply drafts.",
    },
  ]);
  const [input, setInput] = useState("");
  const [chatLoading, setChatLoading] = useState(false);
  const chatEndRef = useRef(null);

  async function refreshAll(selectedCategory = categoryFilter) {
    try {
      const emailUrl = selectedCategory
        ? `/api/emails?category=${encodeURIComponent(selectedCategory)}`
        : "/api/emails";
      const [h, s, em, dr] = await Promise.all([
        apiFetch("/api/health"),
        apiFetch("/api/stats"),
        apiFetch(emailUrl),
        apiFetch("/api/drafts?status=PENDING"),
      ]);
      setHealth(h);
      setStats(s);
      setEmails(em.emails || []);
      const pending = dr.drafts || [];
      setDrafts(pending);
      setDraftEdits((prev) => {
        const next = { ...prev };
        for (const d of pending) {
          if (next[d.id] === undefined) {
            next[d.id] = d.body;
          }
        }
        return next;
      });
    } catch (err) {
      setNotice({ type: "error", text: err.message });
    }
  }

  useEffect(() => {
    refreshAll();
  }, []);

  useEffect(() => {
    refreshAll(categoryFilter);
  }, [categoryFilter]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, chatLoading]);

  async function handlePoll(demo = false) {
    setBusyAction(true);
    setNotice(null);
    try {
      const res = await apiFetch("/api/poll", {
        method: "POST",
        body: JSON.stringify({ limit: 10, demo }),
      });
      setNotice({
        type: "info",
        text: `Processed ${res.processed} email(s), skipped ${res.skipped}, created ${res.drafts_created} draft(s).`,
      });
      await refreshAll();
    } catch (err) {
      setNotice({ type: "error", text: err.message });
    } finally {
      setBusyAction(false);
    }
  }

  async function handleSendChat(promptText) {
    const text = (promptText ?? input).trim();
    if (!text || chatLoading) return;

    const historyPayload = messages.filter(
      (m) => m.role === "user" || m.role === "assistant"
    );
    setMessages((prev) => [...prev, { role: "user", content: text }]);
    if (!promptText) setInput("");
    setChatLoading(true);
    setNotice(null);

    try {
      const res = await apiFetch("/api/chat", {
        method: "POST",
        body: JSON.stringify({ message: text, history: historyPayload }),
      });
      setMessages((prev) => [...prev, { role: "assistant", content: res.reply }]);
      await refreshAll();
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        { role: "assistant", content: `Error: ${err.message}` },
      ]);
    } finally {
      setChatLoading(false);
    }
  }

  async function handleSaveDraft(draftId) {
    setBusyAction(true);
    try {
      await apiFetch(`/api/drafts/${draftId}`, {
        method: "PATCH",
        body: JSON.stringify({ body: draftEdits[draftId] ?? "" }),
      });
      setNotice({ type: "info", text: `Saved edits to Draft #${draftId}.` });
      await refreshAll();
    } catch (err) {
      setNotice({ type: "error", text: err.message });
    } finally {
      setBusyAction(false);
    }
  }

  async function handleSendDraft(draftId) {
    setBusyAction(true);
    setNotice(null);
    try {
      // Persist any unsaved textarea edits right before sending
      if (draftEdits[draftId] !== undefined) {
        await apiFetch(`/api/drafts/${draftId}`, {
          method: "PATCH",
          body: JSON.stringify({ body: draftEdits[draftId] }),
        });
      }
      await apiFetch(`/api/drafts/${draftId}/send`, { method: "POST" });
      setNotice({ type: "info", text: `Draft #${draftId} sent via SMTP!` });
      await refreshAll();
    } catch (err) {
      setNotice({ type: "error", text: err.message });
    } finally {
      setBusyAction(false);
    }
  }

  async function handleDiscardDraft(draftId) {
    setBusyAction(true);
    setNotice(null);
    try {
      await apiFetch(`/api/drafts/${draftId}/discard`, { method: "POST" });
      setNotice({ type: "info", text: `Draft #${draftId} discarded.` });
      await refreshAll();
    } catch (err) {
      setNotice({ type: "error", text: err.message });
    } finally {
      setBusyAction(false);
    }
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-icon">
            <Mail size={19} />
          </div>
          <div>
            <h1>Auto Email Agent</h1>
            <div className="brand-sub">
              <span>Model: {health?.model || "loading..."}</span>
              <span>·</span>
              <span>
                IMAP/SMTP:{" "}
                {health?.email_configured ? "Connected" : "Not configured (use Demo or .env)"}
              </span>
            </div>
          </div>
        </div>

        <div className="top-actions">
          <button onClick={() => handlePoll(false)} disabled={busyAction} className="primary">
            <Inbox size={15} /> Poll Inbox
          </button>
          <button onClick={() => handlePoll(true)} disabled={busyAction}>
            <Sparkles size={15} /> Demo Poll
          </button>
          <button onClick={() => refreshAll()} disabled={busyAction}>
            <RefreshCw size={15} /> Refresh
          </button>
        </div>
      </header>

      {notice && (
        <div className={`banner ${notice.type}`}>
          <span>{notice.text}</span>
          <button onClick={() => setNotice(null)} style={{ padding: "2px 8px" }}>
            Dismiss
          </button>
        </div>
      )}

      <section className="stats-grid">
        <div className="stat-card">
          <div className="stat-label">Tracked Emails</div>
          <div className="stat-val">{stats.total_emails}</div>
        </div>
        <div className="stat-card">
          <div className="stat-label">Needs Reply</div>
          <div className="stat-val">{stats.needs_reply}</div>
        </div>
        <div className="stat-card">
          <div className="stat-label">Pending Drafts</div>
          <div className="stat-val">{stats.pending_drafts}</div>
        </div>
        <div className="stat-card">
          <div className="stat-label">Sent Replies</div>
          <div className="stat-val">{stats.sent_drafts}</div>
        </div>
      </section>

      <main className="workspace">
        {/* Left: Interactive Agent Chat */}
        <section className="panel">
          <div className="panel-head">
            <div className="panel-title">
              <Bot size={16} /> Agent Chat
            </div>
          </div>

          <div className="chat-messages">
            {messages.map((m, idx) => (
              <div key={idx} className={`msg ${m.role}`}>
                {m.content}
              </div>
            ))}
            {chatLoading && <div className="msg assistant">Thinking...</div>}
            <div ref={chatEndRef} />
          </div>

          <div className="quick-prompts">
            {QUICK_PROMPTS.map((q) => (
              <button
                key={q}
                type="button"
                className="chip"
                onClick={() => handleSendChat(q)}
                disabled={chatLoading}
              >
                {q}
              </button>
            ))}
          </div>

          <form
            className="chat-form"
            onSubmit={(e) => {
              e.preventDefault();
              handleSendChat();
            }}
          >
            <input
              type="text"
              placeholder="Ask the agent to triage, summarize, or draft a reply..."
              value={input}
              onChange={(e) => setInput(e.target.value)}
              disabled={chatLoading}
            />
            <button type="submit" className="primary" disabled={chatLoading || !input.trim()}>
              <Send size={15} /> Send
            </button>
          </form>
        </section>

        {/* Right: Inbox & Pending Drafts Workbench */}
        <section className="panel">
          <div className="panel-head">
            <div className="tabs">
              <button
                className={`tab-btn ${activeTab === "inbox" ? "active" : ""}`}
                onClick={() => setActiveTab("inbox")}
              >
                Inbox ({emails.length})
              </button>
              <button
                className={`tab-btn ${activeTab === "drafts" ? "active" : ""}`}
                onClick={() => setActiveTab("drafts")}
              >
                Pending Drafts ({drafts.length})
              </button>
            </div>

            {activeTab === "inbox" && (
              <select
                value={categoryFilter}
                onChange={(e) => setCategoryFilter(e.target.value)}
                style={{ padding: "5px 9px", fontSize: "12.5px" }}
              >
                <option value="">All Categories</option>
                <option value="urgent">urgent</option>
                <option value="action_required">action_required</option>
                <option value="meeting">meeting</option>
                <option value="fyi">fyi</option>
                <option value="newsletter">newsletter</option>
                <option value="spam">spam</option>
              </select>
            )}
          </div>

          <div className="panel-body">
            {activeTab === "inbox" ? (
              emails.length === 0 ? (
                <div className="empty">
                  No triaged emails yet. Click <strong>Poll Inbox</strong> or{" "}
                  <strong>Demo Poll</strong>.
                </div>
              ) : (
                emails.map((em) => (
                  <div key={em.id} className="item-card">
                    <div className="item-top">
                      <div className="item-subject">{em.subject}</div>
                      <div style={{ display: "flex", gap: 6 }}>
                        <span className={`badge b-${em.priority}`}>{em.priority}</span>
                        <span className="badge b-blue">{em.category}</span>
                      </div>
                    </div>
                    <div className="item-meta">
                      From: {em.sender} {em.needs_reply ? "· Reply Needed" : ""}
                    </div>
                    <div style={{ fontSize: "13px" }}>{em.summary || em.body_preview}</div>
                  </div>
                ))
              )
            ) : drafts.length === 0 ? (
              <div className="empty">No pending reply drafts waiting for approval.</div>
            ) : (
              drafts.map((d) => (
                <div key={d.id} className="item-card">
                  <div className="item-top">
                    <div className="item-subject">
                      Draft #{d.id} · {d.subject}
                    </div>
                    <span className="badge b-medium">{d.status}</span>
                  </div>
                  <div className="item-meta">To: {d.to_email}</div>
                  <textarea
                    className="draft-textarea"
                    value={draftEdits[d.id] ?? d.body}
                    onChange={(e) =>
                      setDraftEdits((prev) => ({ ...prev, [d.id]: e.target.value }))
                    }
                  />
                  <div className="draft-actions">
                    <button onClick={() => handleSaveDraft(d.id)} disabled={busyAction}>
                      Save Edit
                    </button>
                    <button
                      className="success"
                      onClick={() => handleSendDraft(d.id)}
                      disabled={busyAction}
                    >
                      <Check size={14} /> Approve &amp; Send
                    </button>
                    <button
                      className="danger"
                      onClick={() => handleDiscardDraft(d.id)}
                      disabled={busyAction}
                    >
                      <Trash2 size={14} /> Discard
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        </section>
      </main>
    </div>
  );
}
