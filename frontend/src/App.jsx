import { useEffect, useRef, useState } from "react";
import { authClient } from "./lib/auth-client.js";

const PRESETS = {
  followup: {
    label: "API Follow-up",
    description: "Follow up on shared API benchmarks and propose a quick technical sync.",
    prompt:
      "Write a concise follow-up to Maya Chen at Linear (maya.chen@linear.app) regarding the Q1 API latency benchmarks we shared, and propose a 20-minute technical sync on Thursday afternoon.",
    to: "maya.chen@linear.app",
    subject: "Q1 API latency benchmarks + quick Thursday sync",
    body: "<p>Hi Maya,</p><p>Following up on the Q1 API latency benchmarks we shared earlier this week. Our p99 response time dropped from <strong>184ms to 62ms</strong> after moving the ingestion queue to async batching.</p><p>Would you be open to a 20-minute sync this Thursday afternoon to walk through the trace data and confirm next steps for the rollout?</p><p>Best,<br>Alex</p>",
  },
  outreach: {
    label: "Cold Outreach",
    description: "Short outbound note introducing your product and requesting a 15-minute intro.",
    prompt:
      "Draft a short cold outreach email to Samira Patel at Vercel (samira.patel@vercel.com) introducing our autonomous incident triage agent and asking for 15 minutes next week.",
    to: "samira.patel@vercel.com",
    subject: "Cutting incident triage time by 60% for distributed teams",
    body: "<p>Hi Samira,</p><p>I noticed your team has been scaling edge observability across multi-region deployments. We built an autonomous incident triage agent that correlates deploy diffs with p95 spikes in under 30 seconds.</p><p>Would you have 15 minutes next Tuesday to see how it handles a live failure replay?</p><p>Best,<br>Alex</p>",
  },
  update: {
    label: "Release Update",
    description: "Structured engineering changelog announcement for beta users.",
    prompt:
      "Write a product release update to our beta engineering users (beta-engineers@novaflow.io) announcing webhook retry policies and improved Redis stream durability.",
    to: "beta-engineers@novaflow.io",
    subject: "Release v2.4: Deterministic webhook retries & Redis durability",
    body: "<p>Hey everyone,</p><p>We just shipped <strong>v2.4</strong> with two reliability upgrades requested by teams running high-throughput pipelines:</p><ul><li>Exponential backoff with idempotency keys for all webhook deliveries</li><li>Zero-loss Redis stream checkpointing during worker restarts</li></ul><p>Reply directly if you want early access to the new telemetry dashboard.</p><p>Cheers,<br>Alex</p>",
  },
};

const TONES = ["Direct", "Warm", "Executive"];

let onUnauthorizedHandler = null;

async function apiFetch(path, options = {}) {
  const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;
  const headers = isFormData
    ? { ...(options.headers || {}) }
    : { "Content-Type": "application/json", ...(options.headers || {}) };
  const res = await fetch(path, {
    ...options,
    credentials: "include",
    headers,
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && !path.startsWith("/api/auth/")) {
    if (typeof onUnauthorizedHandler === "function") {
      onUnauthorizedHandler();
    }
  }
  if (!res.ok) {
    throw new Error(data.detail || data.error || `Request failed (${res.status})`);
  }
  return data;
}

function GmailLogo({ className = "w-5 h-5" }) {
  return (
    <svg className={className} viewBox="0 0 24 24" aria-hidden="true">
      <path
        fill="#EA4335"
        d="M12 11.4 3.6 5.2A2.4 2.4 0 0 1 5.2 4.8h13.6c.6 0 1.1.2 1.6.4L12 11.4z"
      />
      <path
        fill="#4285F4"
        d="M3.6 5.2 2 6.4V17a2.2 2.2 0 0 0 2.2 2.2H6v-8.8l6 4.4 6-4.4v8.8h1.8A2.2 2.2 0 0 0 22 17V6.4l-1.6-1.2L12 11.4 3.6 5.2z"
      />
      <path fill="#34A853" d="M18 10.4v8.8h1.8A2.2 2.2 0 0 0 22 17V6.4l-4 4z" />
      <path fill="#FBBC05" d="M2 6.4V17a2.2 2.2 0 0 0 2.2 2.2H6v-8.8l-4-4z" />
    </svg>
  );
}

export default function App() {
  const [authState, setAuthState] = useState({
    loading: true,
    authenticated: false,
    googleConfigured: false,
    redirectUri: "",
    signingIn: false,
    user: null,
    error: null,
  });

  const [activeNav, setActiveNav] = useState("compose");
  const [health, setHealth] = useState(null);
  const [hasGmailSend, setHasGmailSend] = useState(true);

  // Prompt & Compose state (empty by default)
  const [prompt, setPrompt] = useState("");
  const [selectedTone, setSelectedTone] = useState("Direct");
  const [emailTo, setEmailTo] = useState("");
  const [recipients, setRecipients] = useState([]);
  const [bulkMode, setBulkMode] = useState("individual"); // "individual" | "group"
  const [showBulkPaste, setShowBulkPaste] = useState(false);
  const [bulkPasteText, setBulkPasteText] = useState("");
  const bulkFileInputRef = useRef(null);
  const [emailCc, setEmailCc] = useState("");
  const [emailBcc, setEmailBcc] = useState("");
  const [showCc, setShowCc] = useState(false);
  const [showBcc, setShowBcc] = useState(false);
  const [emailSubject, setEmailSubject] = useState("");
  const [currentDraftId, setCurrentDraftId] = useState(null);

  const [editorVisible, setEditorVisible] = useState(true);
  const [editorMinimized, setEditorMinimized] = useState(false);
  const [editorExpanded, setEditorExpanded] = useState(false);
  const [showFormatting, setShowFormatting] = useState(true);
  const [draftStatus, setDraftStatus] = useState("Ready");
  const [wordCount, setWordCount] = useState(0);

  const [isGenerating, setIsGenerating] = useState(false);
  const [generatingMode, setGeneratingMode] = useState("standard");
  const [isEditingAi, setIsEditingAi] = useState(false);
  const [isHumanizing, setIsHumanizing] = useState(false);
  const [isSavingDraft, setIsSavingDraft] = useState(false);
  const [isSending, setIsSending] = useState(false);

  // Loaded HTML email template mode (null = normal rich-text compose)
  const [templateHtml, setTemplateHtml] = useState(null);
  const [composeViewMode, setComposeViewMode] = useState("preview"); // "preview" | "html"

  // Templates gallery state
  const [templatesList, setTemplatesList] = useState([]);
  const [templateStyleFilter, setTemplateStyleFilter] = useState("basic");
  const [templateSearch, setTemplateSearch] = useState("");
  const [selectedTemplate, setSelectedTemplate] = useState(null);
  const [templatePreviewTab, setTemplatePreviewTab] = useState("visual"); // "visual" | "text"
  const [loadingTemplate, setLoadingTemplate] = useState(false);

  // Document upload / drag-and-drop state (Prompt RAG)
  const [attachedDoc, setAttachedDoc] = useState(null); // { filename, text, char_count }
  const [isUploadingDoc, setIsUploadingDoc] = useState(false);
  const [isDraggingDoc, setIsDraggingDoc] = useState(false);
  const fileInputRef = useRef(null);

  // Outgoing email file attachments (Compose toolbar)
  const [emailAttachments, setEmailAttachments] = useState([]); // [{ filename, content_type, size, data_b64 }]
  const attachInputRef = useRef(null);

  const [banner, setBanner] = useState(null); // { type: 'success' | 'error', text: string }

  // Drafts & Sent lists from SQLite
  const [pendingDrafts, setPendingDrafts] = useState([]);
  const [sentDrafts, setSentDrafts] = useState([]);

  const editorRef = useRef(null);

  function parseEmailTokens(raw) {
    if (!raw) return [];
    const tokens = String(raw)
      .split(/[\s,;<>()]+/)
      .map((t) => t.trim())
      .filter((t) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(t));
    const seen = new Set();
    const out = [];
    for (const email of tokens) {
      const lower = email.toLowerCase();
      if (!seen.has(lower)) {
        seen.add(lower);
        out.push(email);
      }
    }
    return out;
  }

  function mergeRecipientLists(existing, incoming) {
    const seen = new Set(existing.map((e) => e.toLowerCase()));
    const next = [...existing];
    for (const item of incoming) {
      const key = item.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        next.push(item);
      }
    }
    return next;
  }

  function addRecipientsFromText(rawText, clearInput = true) {
    const parsed = parseEmailTokens(rawText);
    if (parsed.length === 0) {
      if (String(rawText || "").trim()) {
        setBanner({ type: "error", text: "Enter a valid email address (e.g. name@company.com)." });
      }
      return 0;
    }
    setRecipients((prev) => mergeRecipientLists(prev, parsed));
    if (clearInput) setEmailTo("");
    setBanner(null);
    return parsed.length;
  }

  function removeRecipient(addr) {
    setRecipients((prev) => prev.filter((item) => item.toLowerCase() !== addr.toLowerCase()));
  }

  function getAllRecipients() {
    return mergeRecipientLists(recipients, parseEmailTokens(emailTo));
  }

  function applyRecipientString(raw) {
    const parsed = parseEmailTokens(raw || "");
    if (parsed.length > 1) {
      setRecipients(parsed);
      setEmailTo("");
    } else if (parsed.length === 1) {
      setRecipients([]);
      setEmailTo(parsed[0]);
    } else {
      setRecipients([]);
      setEmailTo(raw || "");
    }
  }

  async function handleUploadBulkList(file) {
    if (!file) return;
    try {
      const text = await file.text();
      const added = addRecipientsFromText(text, false);
      if (added > 0) {
        setBanner({ type: "success", text: `Added ${added} recipient(s) from ${file.name}` });
        setShowBulkPaste(false);
        setBulkPasteText("");
      } else {
        setBanner({ type: "error", text: `No valid email addresses found in ${file.name}` });
      }
    } catch (err) {
      setBanner({ type: "error", text: err.message || "Failed to read email list file." });
    } finally {
      if (bulkFileInputRef.current) bulkFileInputRef.current.value = "";
    }
  }

  function syncWordCount() {
    const text = (editorRef.current?.innerText || "").trim();
    const count = text ? text.split(/\s+/).length : 0;
    setWordCount(count);
  }

  function setEditorHtml(html) {
    if (editorRef.current) {
      editorRef.current.innerHTML = html;
      syncWordCount();
    }
  }

  function getCurrentHtmlBody() {
    if (templateHtml !== null) return templateHtml;
    return editorRef.current?.innerHTML || "";
  }

  function getCurrentPlainBody() {
    if (templateHtml !== null) {
      const tmp = document.createElement("div");
      tmp.innerHTML = templateHtml;
      return (tmp.innerText || tmp.textContent || "").trim();
    }
    return (editorRef.current?.innerText || "").trim();
  }

  function applyBodyContent(html) {
    const isFull = /<!doctype|<table/i.test(html || "");
    if (isFull) {
      setTemplateHtml(html);
      setComposeViewMode("preview");
      const tmp = document.createElement("div");
      tmp.innerHTML = html;
      const t = (tmp.innerText || "").trim();
      setWordCount(t ? t.split(/\s+/).length : 0);
    } else {
      setTemplateHtml(null);
      setTimeout(() => setEditorHtml(html || ""), 0);
    }
  }

  async function refreshData() {
    try {
      const [h, pend, sent, tpls, gs] = await Promise.all([
        apiFetch("/api/health"),
        apiFetch("/api/drafts?status=PENDING"),
        apiFetch("/api/drafts?status=SENT"),
        apiFetch("/api/templates"),
        apiFetch("/api/gmail-status").catch(() => ({ has_gmail_send: true })),
      ]);
      setHealth(h);
      setHasGmailSend(gs?.has_gmail_send !== false);
      setPendingDrafts(pend.drafts || []);
      setSentDrafts(sent.drafts || []);
      const list = tpls.templates || [];
      setTemplatesList(list);
      if (list.length > 0 && !selectedTemplate) {
        const firstBasic = list.find((t) => t.style === "basic") || list[0];
        selectTemplatePreview(firstBasic.id);
      }
    } catch {
      // Backend might be restarting
    }
  }

  async function selectTemplatePreview(templateId) {
    setLoadingTemplate(true);
    try {
      const detail = await apiFetch(`/api/templates/${templateId}`);
      setSelectedTemplate(detail);
      setTemplatePreviewTab("visual");
    } catch (err) {
      const msg = err.message || "Failed to send email.";
      const needsGrant =
        /gmail send permission|insufficient authentication scopes|Sign in with Gmail/i.test(msg);
      if (needsGrant) setHasGmailSend(false);
      setBanner({ type: "error", text: msg, needsGmailGrant: needsGrant });
    } finally {
      setLoadingTemplate(false);
    }
  }

  function handleUseSelectedTemplate() {
    if (!selectedTemplate) return;
    setActiveNav("compose");
    setEmailSubject(selectedTemplate.subject_hint || selectedTemplate.name);
    setCurrentDraftId(null);
    setEditorVisible(true);
    setEditorMinimized(false);
    setBanner({
      type: "success",
      text: `Loaded "${selectedTemplate.name}" (${selectedTemplate.style}). Ask the agent to customize it or attach a doc!`,
    });
    setDraftStatus(`Template: ${selectedTemplate.name}`);
    applyBodyContent(selectedTemplate.html || "");
  }

  async function loadSession() {
    const params = new URLSearchParams(window.location.search);
    const urlError = params.get("error") || params.get("auth_error");
    if (urlError) {
      window.history.replaceState({}, "", window.location.pathname);
    }

    let healthInfo = null;
    try {
      healthInfo = await apiFetch("/api/health");
      setHealth(healthInfo);
    } catch {
      // Backend might still be starting
    }

    try {
      const sessionRes = await authClient.getSession();
      const user = sessionRes?.data?.user || null;
      const sessionError = sessionRes?.error?.message || null;
      if (user) {
        setAuthState({
          loading: false,
          authenticated: true,
          googleConfigured: Boolean(healthInfo?.google_oauth_configured),
          redirectUri: healthInfo?.google_redirect_uri || "",
          signingIn: false,
          user,
          error: urlError,
        });
        await refreshData();
      } else {
        setAuthState({
          loading: false,
          authenticated: false,
          googleConfigured: Boolean(healthInfo?.google_oauth_configured),
          redirectUri: healthInfo?.google_redirect_uri || "",
          signingIn: false,
          user: null,
          error: urlError || sessionError,
        });
      }
    } catch (err) {
      setAuthState({
        loading: false,
        authenticated: false,
        googleConfigured: Boolean(healthInfo?.google_oauth_configured),
        redirectUri: healthInfo?.google_redirect_uri || "",
        signingIn: false,
        user: null,
        error: urlError || err.message,
      });
    }
  }

  async function handleSignInWithGmail() {
    setAuthState((prev) => ({ ...prev, signingIn: true, error: null }));
    try {
      const res = await authClient.signIn.social({
        provider: "google",
        callbackURL: `${window.location.origin}/`,
      });
      if (res?.error) {
        throw new Error(res.error.message || "Google sign-in failed.");
      }
    } catch (err) {
      setAuthState((prev) => ({
        ...prev,
        signingIn: false,
        error: err.message || "Failed to start Gmail sign-in.",
      }));
    }
  }

  async function handleGrantGmailAccess() {
    try {
      const linkRes = await authClient.linkSocial({
        provider: "google",
        scopes: ["https://www.googleapis.com/auth/gmail.send"],
        callbackURL: `${window.location.origin}/`,
      });
      if (linkRes?.error) {
        await handleSignInWithGmail();
      }
    } catch {
      await handleSignInWithGmail();
    }
  }

  async function handleLogout() {
    try {
      await authClient.signOut();
    } catch {
      // Clear local session view regardless
    }
    handleResetSession();
    setPendingDrafts([]);
    setSentDrafts([]);
    setTemplatesList([]);
    setSelectedTemplate(null);
    setAuthState((prev) => ({
      ...prev,
      loading: false,
      authenticated: false,
      signingIn: false,
      user: null,
      error: null,
    }));
  }

  useEffect(() => {
    onUnauthorizedHandler = () => {
      setAuthState((prev) => ({
        ...prev,
        loading: false,
        authenticated: false,
        user: null,
      }));
    };
    loadSession();
    return () => {
      onUnauthorizedHandler = null;
    };
  }, []);

  function applyPreset(key) {
    const p = PRESETS[key];
    if (!p) return;
    setActiveNav("compose");
    setPrompt(p.prompt);
    setEmailTo(p.to);
    setEmailSubject(p.subject);
    setCurrentDraftId(null);
    setEditorVisible(true);
    setEditorMinimized(false);
    setBanner(null);
    setDraftStatus("Ready to edit");
    setTimeout(() => setEditorHtml(p.body), 0);
  }

  async function uploadDocumentFile(file) {
    if (!file) return;
    setIsUploadingDoc(true);
    setBanner(null);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await apiFetch("/api/upload-doc", {
        method: "POST",
        body: form,
      });
      if (attachedDoc?.preview_url) {
        URL.revokeObjectURL(attachedDoc.preview_url);
      }
      const previewUrl = res.is_image ? URL.createObjectURL(file) : null;
      setAttachedDoc({ ...res, preview_url: previewUrl });
      setBanner({
        type: "success",
        text: res.is_image
          ? `Attached image ${res.filename} (${res.width}×${res.height}) — extracted ${res.char_count.toLocaleString()} chars`
          : `Attached ${res.filename} (${res.char_count.toLocaleString()} chars) — ready to draft with recipe-draft-email-from-doc`,
      });
    } catch (err) {
      const msg = err.message || "Failed to send email.";
      const needsGrant =
        /gmail send permission|insufficient authentication scopes|Sign in with Gmail/i.test(msg);
      if (needsGrant) setHasGmailSend(false);
      setBanner({ type: "error", text: msg, needsGmailGrant: needsGrant });
    } finally {
      setIsUploadingDoc(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  }

  function handlePromptPaste(e) {
    const items = Array.from(e.clipboardData?.items || []);
    const imgItem = items.find((it) => it.type && it.type.startsWith("image/"));
    if (imgItem) {
      const file = imgItem.getAsFile();
      if (file) {
        e.preventDefault();
        const named =
          file.name && file.name !== "image.png"
            ? file
            : new File([file], `pasted_${Date.now()}.png`, { type: file.type });
        uploadDocumentFile(named);
      }
    }
  }

  async function handleGenerate(mode = "standard") {
    const trimmed = prompt.trim();
    if ((!trimmed && !attachedDoc) || isGenerating) return;
    setIsGenerating(true);
    setGeneratingMode(mode);
    setBanner(null);
    setEditorVisible(true);
    setEditorMinimized(false);
    setDraftStatus(mode === "marketing" ? "Drafting marketing..." : "Generating...");

    try {
      const res = await apiFetch("/api/generate", {
        method: "POST",
        body: JSON.stringify({
          prompt: trimmed,
          tone: selectedTone,
          mode,
          doc_text: attachedDoc?.text || null,
          doc_name: attachedDoc?.filename || null,
        }),
      });
      if (res.to_email) applyRecipientString(res.to_email);
      if (res.subject) setEmailSubject(res.subject);
      setCurrentDraftId(res.draft_id || null);
      applyBodyContent(res.html_body || "<p></p>");
      setDraftStatus(
        res.skill_used ? `${selectedTone} · ${res.skill_used}` : `${selectedTone} draft`
      );
      await refreshData();
    } catch (err) {
      setDraftStatus(
        err.message?.toLowerCase().includes("invalid prompt")
          ? "Invalid prompt"
          : "Generation failed"
      );
      setBanner({ type: "error", text: err.message });
    } finally {
      setIsGenerating(false);
    }
  }

  async function handleEditWithAgent() {
    const currentHtml = getCurrentHtmlBody();
    const trimmed = prompt.trim();
    if (!currentHtml.trim()) {
      setBanner({ type: "error", text: "Load a template or write/generate a draft first before editing." });
      return;
    }
    if (!trimmed && !attachedDoc) {
      setBanner({ type: "error", text: "Enter edit instructions or attach a document for the agent to apply." });
      return;
    }
    setIsEditingAi(true);
    setBanner(null);
    setEditorVisible(true);
    setEditorMinimized(false);
    setDraftStatus("Agent editing...");

    try {
      const res = await apiFetch("/api/edit-draft", {
        method: "POST",
        body: JSON.stringify({
          instruction: trimmed,
          to_email: getAllRecipients().join(", "),
          subject: emailSubject,
          html_body: currentHtml,
          tone: selectedTone,
          doc_text: attachedDoc?.text || null,
          doc_name: attachedDoc?.filename || null,
          draft_id: currentDraftId,
        }),
      });
      if (res.to_email) applyRecipientString(res.to_email);
      if (res.subject) setEmailSubject(res.subject);
      if (res.draft_id) setCurrentDraftId(res.draft_id);
      if (res.html_body) applyBodyContent(res.html_body);
      setDraftStatus(`Edited · ${res.skill_used || "template-editor"}`);
      setBanner({ type: "success", text: res.changes_summary || "Draft updated by agent." });
      await refreshData();
    } catch (err) {
      setDraftStatus(
        err.message?.toLowerCase().includes("invalid prompt")
          ? "Invalid prompt"
          : "Edit failed"
      );
      setBanner({ type: "error", text: err.message });
    } finally {
      setIsEditingAi(false);
    }
  }

  async function handleHumanize() {
    const html = getCurrentHtmlBody();
    if (!html.trim() || isHumanizing) return;
    setIsHumanizing(true);
    setBanner(null);
    setDraftStatus("Humanizing...");

    try {
      const res = await apiFetch("/api/humanize", {
        method: "POST",
        body: JSON.stringify({
          subject: emailSubject,
          html_body: html,
          draft_id: currentDraftId,
        }),
      });
      if (res.subject) setEmailSubject(res.subject);
      if (res.html_body) applyBodyContent(res.html_body);
      setDraftStatus(`Humanized (${res.skill_used || "humanizer-zh"})`);
      await refreshData();
    } catch (err) {
      setDraftStatus("Ready");
      setBanner({ type: "error", text: err.message });
    } finally {
      setIsHumanizing(false);
    }
  }

  async function handleSaveAsDraft() {
    const html = getCurrentHtmlBody();
    const plain = getCurrentPlainBody();
    const allTo = getAllRecipients();
    const toString = allTo.join(", ") || emailTo.trim();
    if (!toString && !emailSubject.trim() && !plain) {
      setBanner({ type: "error", text: "Write something before saving as a draft." });
      return;
    }
    setIsSavingDraft(true);
    setBanner(null);

    try {
      let savedDraft;
      if (currentDraftId) {
        const res = await apiFetch(`/api/drafts/${currentDraftId}`, {
          method: "PATCH",
          body: JSON.stringify({
            to_email: toString || "recipient@example.com",
            subject: emailSubject.trim() || "(No Subject)",
            body: html,
          }),
        });
        savedDraft = res.draft;
      } else {
        const res = await apiFetch("/api/drafts", {
          method: "POST",
          body: JSON.stringify({
            to_email: toString || "recipient@example.com",
            subject: emailSubject.trim() || "(No Subject)",
            body: html,
          }),
        });
        savedDraft = res.draft;
        setCurrentDraftId(savedDraft?.id || null);
      }
      setDraftStatus(`Draft #${savedDraft?.id} saved`);
      setBanner({ type: "success", text: `Saved Draft #${savedDraft?.id}` });
      await refreshData();
    } catch (err) {
      const msg = err.message || "Failed to send email.";
      const needsGrant =
        /gmail send permission|insufficient authentication scopes|Sign in with Gmail/i.test(msg);
      if (needsGrant) setHasGmailSend(false);
      setBanner({ type: "error", text: msg, needsGmailGrant: needsGrant });
    } finally {
      setIsSavingDraft(false);
    }
  }

  async function handlePickEmailAttachments(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const loaded = [];
    for (const file of files) {
      if (file.size > 15 * 1024 * 1024) {
        setBanner({ type: "error", text: `'${file.name}' exceeds 15 MB attachment limit.` });
        continue;
      }
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error(`Failed to read ${file.name}`));
        reader.readAsDataURL(file);
      });
      const b64 = String(dataUrl).split(",")[1] || "";
      loaded.push({
        filename: file.name,
        content_type: file.type || "application/octet-stream",
        size: file.size,
        data_b64: b64,
      });
    }
    if (loaded.length) {
      setEmailAttachments((prev) => [...prev, ...loaded]);
    }
    if (attachInputRef.current) attachInputRef.current.value = "";
  }

  async function handleSendEmail() {
    const allRecipients = getAllRecipients();
    if (allRecipients.length === 0) {
      setBanner({ type: "error", text: "Please enter at least one valid recipient email address." });
      return;
    }
    const html = getCurrentHtmlBody();
    const plain = getCurrentPlainBody();
    setIsSending(true);
    setBanner(null);

    const serializedAttachments = emailAttachments.map((a) => ({
      filename: a.filename,
      content_type: a.content_type,
      data_b64: a.data_b64,
    }));

    try {
      if (allRecipients.length > 1) {
        const res = await apiFetch("/api/send-bulk", {
          method: "POST",
          body: JSON.stringify({
            recipients: allRecipients,
            cc: showCc && emailCc.trim() ? emailCc.trim() : null,
            bcc: showBcc && emailBcc.trim() ? emailBcc.trim() : null,
            subject: emailSubject.trim() || "(No Subject)",
            html_body: html,
            plain_body: plain,
            draft_id: currentDraftId,
            mode: bulkMode,
            attachments: serializedAttachments,
          }),
        });
        setDraftStatus(res.failed_count ? `Sent ${res.sent_count}/${allRecipients.length}` : "Sent Bulk");
        setBanner({
          type: res.failed_count ? "error" : "success",
          text: res.failed_count
            ? `Sent to ${res.sent_count} recipient(s), failed for ${res.failed_count}: ${res.failed.map((f) => f.email).join(", ")}`
            : `Bulk email sent to ${res.sent_count} recipients (${bulkMode === "individual" ? "individually" : "group"})`,
        });
      } else {
        await apiFetch("/api/send", {
          method: "POST",
          body: JSON.stringify({
            to_email: allRecipients[0],
            cc: showCc && emailCc.trim() ? emailCc.trim() : null,
            bcc: showBcc && emailBcc.trim() ? emailBcc.trim() : null,
            subject: emailSubject.trim() || "(No Subject)",
            html_body: html,
            plain_body: plain,
            draft_id: currentDraftId,
            attachments: serializedAttachments,
          }),
        });
        setDraftStatus("Sent");
        setBanner({ type: "success", text: `Email sent to ${allRecipients[0]}` });
      }
      setCurrentDraftId(null);
      setEmailAttachments([]);
      setRecipients([]);
      setEmailTo("");
      await refreshData();
    } catch (err) {
      const msg = err.message || "Failed to send email.";
      const needsGrant =
        /gmail send permission|insufficient authentication scopes|Sign in with Gmail/i.test(msg);
      if (needsGrant) setHasGmailSend(false);
      setBanner({ type: "error", text: msg, needsGmailGrant: needsGrant });
    } finally {
      setIsSending(false);
    }
  }

  async function handleDiscardDraft(idToDiscard = currentDraftId) {
    if (idToDiscard) {
      try {
        await apiFetch(`/api/drafts/${idToDiscard}/discard`, { method: "POST" });
        await refreshData();
      } catch {
        // Ignore if already removed
      }
    }
    if (idToDiscard === currentDraftId) {
      setCurrentDraftId(null);
      setTemplateHtml(null);
      setEmailAttachments([]);
      setRecipients([]);
      setEmailTo("");
      setEmailCc("");
      setEmailBcc("");
      setEmailSubject("");
      setEditorHtml("");
      setDraftStatus("Ready");
      setBanner(null);
    }
  }

  function handleResetSession() {
    setPrompt("");
    setAttachedDoc(null);
    setTemplateHtml(null);
    setEmailAttachments([]);
    setRecipients([]);
    setShowBulkPaste(false);
    setBulkPasteText("");
    setEmailTo("");
    setEmailCc("");
    setEmailBcc("");
    setEmailSubject("");
    setCurrentDraftId(null);
    setEditorVisible(true);
    setEditorMinimized(false);
    setEditorHtml("");
    setDraftStatus("Ready");
    setBanner(null);
  }

  function openDraftInCompose(d) {
    setActiveNav("compose");
    applyRecipientString(d.to_email || "");
    setEmailSubject(d.subject || "");
    setCurrentDraftId(d.id);
    setEditorVisible(true);
    setEditorMinimized(false);
    setDraftStatus(`Draft #${d.id}`);
    setBanner(null);
    const bodyHtml = d.body?.trim().startsWith("<")
      ? d.body
      : `<p>${(d.body || "").replace(/\n\n/g, "</p><p>").replace(/\n/g, "<br>")}</p>`;
    applyBodyContent(bodyHtml);
  }

  function execFormat(cmd, val = null) {
    document.execCommand(cmd, false, val);
    editorRef.current?.focus();
    syncWordCount();
  }

  function handleInsertLink() {
    const url = window.prompt("Enter link URL (https://...):");
    if (url && url.trim()) {
      execFormat("createLink", url.trim());
    }
  }

  if (authState.loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface px-page-margin">
        <div className="inline-flex items-center gap-2 rounded-full border border-outline-variant bg-surface-container-lowest px-gutter-lg py-2.5 shadow-sm font-label text-label-lg text-on-surface-variant">
          <span className="w-2.5 h-2.5 rounded-full bg-accent animate-pulse" aria-hidden="true" />
          <span>Checking Gmail session...</span>
        </div>
      </div>
    );
  }

  if (!authState.authenticated || !authState.user) {
    return (
      <div className="min-h-screen flex flex-col items-center justify-center bg-surface px-page-margin py-gutter-xl">
        <article className="w-full max-w-md bg-surface-container-lowest border border-outline-variant rounded-xl p-gutter-xl shadow-sm flex flex-col gap-gutter-lg">
          <div className="flex flex-col gap-gutter-xs text-center">
            <div className="mx-auto inline-flex items-center gap-1.5 rounded-full bg-surface-container border border-outline-variant px-3 py-1 font-label text-label-md text-on-surface-variant mb-1">
              <span className="w-2 h-2 rounded-full bg-status-dot" aria-hidden="true" />
              <span>Gmail Authentication Only</span>
            </div>
            <h1 className="font-display text-display-lg-mobile md:text-display-lg text-on-surface">
              Email <span className="text-accent">Agent</span>
            </h1>
            <p className="font-body text-body-md text-on-surface-variant text-pretty">
              Sign in with your Gmail account to draft, refine, and send emails directly from your workspace.
            </p>
          </div>

          {authState.error && (
            <div
              role="alert"
              className="rounded-lg border border-error/40 bg-error/10 px-gutter-md py-3 font-body text-body-md text-error text-center"
            >
              {authState.error}
            </div>
          )}

          <button
            type="button"
            onClick={handleSignInWithGmail}
            disabled={authState.signingIn}
            className="w-full inline-flex items-center justify-center gap-3 rounded-full bg-primary text-on-primary px-gutter-lg py-3 font-label text-label-lg hover:opacity-90 disabled:opacity-60 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent transition-opacity duration-state-change ease-state-change cursor-pointer shadow-sm"
          >
            <span className="inline-flex items-center justify-center w-6 h-6 rounded-full bg-surface-container-lowest">
              <GmailLogo className="w-4 h-4" />
            </span>
            <span>{authState.signingIn ? "Connecting to Gmail..." : "Sign in with Gmail"}</span>
          </button>

          <p className="font-body text-label-md text-on-surface-variant text-center">
            On Google&apos;s permission screen, check{" "}
            <strong className="text-on-surface">&ldquo;Send email on your behalf&rdquo;</strong> so
            you can send drafted emails.
          </p>

          {!authState.googleConfigured && (
            <div className="rounded-lg bg-surface-container-low border border-outline-variant px-gutter-md py-3 font-body text-label-md text-on-surface-variant flex flex-col gap-1">
              <span className="font-semibold text-on-surface">Google OAuth setup required</span>
              <span>
                Add <code className="font-mono text-on-surface">GOOGLE_CLIENT_ID</code> and{" "}
                <code className="font-mono text-on-surface">GOOGLE_CLIENT_SECRET</code> in your{" "}
                <code className="font-mono text-on-surface">.env</code> file, and authorize redirect URI{" "}
                <code className="font-mono text-on-surface break-all">
                  {authState.redirectUri || `${window.location.origin}/api/auth/callback/google`}
                </code>
                .
              </span>
            </div>
          )}
        </article>
      </div>
    );
  }

  return (
    <div className="min-h-screen flex flex-col">
      {/* Floating Pill Navigation */}
      <header className="pt-gutter-lg px-page-margin flex justify-center">
        <nav
          aria-label="Primary navigation"
          className="inline-flex flex-wrap items-center gap-gutter-lg rounded-full border border-outline-variant bg-surface-container-lowest px-gutter-lg py-2 shadow-sm"
        >
          {[
            { id: "compose", label: "Compose" },
            { id: "drafts", label: `Drafts${pendingDrafts.length ? ` (${pendingDrafts.length})` : ""}` },
            { id: "sent", label: `Sent${sentDrafts.length ? ` (${sentDrafts.length})` : ""}` },
            { id: "templates", label: "Templates" },
          ].map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setActiveNav(item.id)}
              className={`font-label text-label-lg transition-colors duration-state-change ease-state-change cursor-pointer ${
                activeNav === item.id
                  ? "text-on-surface font-semibold"
                  : "text-on-surface-variant hover:text-on-surface"
              }`}
            >
              {item.label}
            </button>
          ))}

          <span className="w-px h-4 bg-outline-variant" aria-hidden="true" />

          <span className="inline-flex items-center gap-1.5 rounded-full bg-surface-container text-on-surface border border-outline-variant px-3 py-1 font-label text-label-md">
            <span
              className={`w-2 h-2 rounded-full ${
                health?.groq_configured ? "bg-status-dot" : "bg-error"
              }`}
              aria-hidden="true"
            />
            <span>{health?.groq_configured ? "Agent Ready" : "Check API Key"}</span>
          </span>

          <span className="inline-flex items-center gap-2 rounded-full bg-surface-container-low border border-outline-variant pl-1.5 pr-2.5 py-0.5 font-label text-label-md text-on-surface">
            {(authState.user.image || authState.user.picture) ? (
              <img
                src={authState.user.image || authState.user.picture}
                alt={authState.user.name || authState.user.email}
                className="w-5 h-5 rounded-full object-cover"
                referrerPolicy="no-referrer"
              />
            ) : (
              <span className="w-5 h-5 rounded-full bg-accent text-on-accent inline-flex items-center justify-center text-label-sm font-semibold uppercase">
                {(authState.user.email || "G")[0]}
              </span>
            )}
            <span className="max-w-[160px] truncate">{authState.user.email}</span>
            <button
              type="button"
              onClick={handleLogout}
              title="Sign out"
              className="ml-1 text-on-surface-variant hover:text-error font-semibold cursor-pointer"
            >
              Sign out
            </button>
          </span>
        </nav>
      </header>

      {/* Main Workspace */}
      <main
        className={`flex-1 w-full mx-auto px-page-margin py-gutter-xl flex flex-col gap-gutter-lg ${
          editorExpanded ? "max-w-6xl" : "max-w-5xl"
        }`}
      >
        {/* Page Header */}
        <section className="flex flex-col sm:flex-row sm:items-end justify-between gap-gutter-md">
          <div className="flex flex-col gap-gutter-xs">
            <h1 className="font-display text-display-lg-mobile md:text-display-lg text-on-surface text-balance">
              Email <span className="text-accent">Agent</span>
            </h1>
            <p className="font-body text-body-lg text-on-surface-variant text-pretty max-w-prose">
              Describe the email you want to send, refine the generated draft with rich formatting, humanize the tone, and deliver.
            </p>
          </div>

          <div className="flex items-center gap-gutter-sm">
            <button
              type="button"
              onClick={handleResetSession}
              className="inline-flex items-center gap-1.5 rounded-full bg-secondary text-on-secondary border border-outline-variant px-gutter-md py-2 font-label text-label-md hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
            >
              <span className="material-symbols-outlined text-title-md" aria-hidden="true">
                refresh
              </span>
              <span>New Prompt</span>
            </button>
          </div>
        </section>

        {/* Missing Gmail Send Scope Banner */}
        {!hasGmailSend && (
          <div
            role="alert"
            className="rounded-md border border-error/40 bg-error/10 px-gutter-lg py-gutter-md flex flex-wrap items-center justify-between gap-gutter-md text-error"
          >
            <div className="flex items-center gap-gutter-sm">
              <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                warning
              </span>
              <span className="font-label text-label-lg">
                Gmail send permission wasn&apos;t granted during sign-in. Re-authorize and check &ldquo;Send email on your behalf&rdquo; on Google&apos;s screen.
              </span>
            </div>
            <button
              type="button"
              onClick={handleGrantGmailAccess}
              className="rounded-full bg-primary text-on-primary px-gutter-md py-1.5 font-label text-label-md hover:opacity-90 cursor-pointer"
            >
              Grant Gmail Send Permission
            </button>
          </div>
        )}

        {/* Sent / Error Banner */}
        {banner && (
          <div
            role="status"
            className={`rounded-md px-gutter-lg py-gutter-md flex flex-wrap items-center justify-between gap-gutter-md ${
              banner.type === "error"
                ? "bg-error text-on-error"
                : "bg-success text-on-success"
            }`}
          >
            <div className="flex items-center gap-gutter-sm">
              <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                {banner.type === "error" ? "error" : "check_circle"}
              </span>
              <span className="font-label text-label-lg">{banner.text}</span>
            </div>
            <div className="flex items-center gap-gutter-md shrink-0">
              {banner.needsGmailGrant && (
                <button
                  type="button"
                  onClick={handleGrantGmailAccess}
                  className="rounded-full bg-surface-container-lowest text-on-surface px-gutter-md py-1.5 font-label text-label-md font-semibold hover:opacity-90 cursor-pointer"
                >
                  Give Access
                </button>
              )}
              <button
                type="button"
                onClick={() => setBanner(null)}
                className="font-label text-label-md underline cursor-pointer"
              >
                Dismiss
              </button>
            </div>
          </div>
        )}

        {/* COMPOSE VIEW */}
        {activeNav === "compose" && (
          <>
            {/* 1. Prompt Box Card (Supports Drag & Drop Document Upload) */}
            <article
              onDragOver={(e) => {
                e.preventDefault();
                setIsDraggingDoc(true);
              }}
              onDragLeave={() => setIsDraggingDoc(false)}
              onDrop={(e) => {
                e.preventDefault();
                setIsDraggingDoc(false);
                const droppedFile = e.dataTransfer?.files?.[0];
                if (droppedFile) uploadDocumentFile(droppedFile);
              }}
              className={`border rounded-lg p-gutter-lg flex flex-col gap-gutter-md transition-colors duration-state-change ease-state-change ${
                isDraggingDoc
                  ? "bg-accent-container border-accent"
                  : "bg-surface-container-lowest border-outline-variant"
              }`}
            >
              <header className="flex flex-wrap items-center justify-between gap-gutter-sm">
                <div className="flex items-center gap-gutter-sm">
                  <h2 className="font-title text-title-lg text-on-surface">Prompt</h2>
                </div>

                <div className="flex items-center gap-gutter-sm">
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".pdf,.docx,.txt,.md,.csv,.json,.png,.jpg,.jpeg,.webp,.gif,.bmp"
                    hidden
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) uploadDocumentFile(f);
                    }}
                  />
                  <button
                    type="button"
                    disabled={isUploadingDoc}
                    onClick={() => fileInputRef.current?.click()}
                    className="inline-flex items-center gap-1.5 rounded-full bg-surface-container hover:bg-surface-container-high text-on-surface border border-outline-variant px-3 py-1 font-label text-label-md transition-colors duration-state-change ease-state-change cursor-pointer"
                  >
                    <span className="material-symbols-outlined text-title-md" aria-hidden="true">
                      upload_file
                    </span>
                    <span>{isUploadingDoc ? "Reading..." : "Attach Doc / Image"}</span>
                  </button>
                </div>
              </header>

              {attachedDoc && (
                <div className="flex items-center justify-between gap-gutter-sm rounded DEFAULT border border-outline-variant bg-accent-container/60 px-gutter-md py-2">
                  <div className="flex items-center gap-gutter-sm min-w-0">
                    {attachedDoc.is_image && attachedDoc.preview_url ? (
                      <img
                        src={attachedDoc.preview_url}
                        alt={attachedDoc.filename}
                        className="w-10 h-10 rounded object-cover border border-outline-variant shrink-0 bg-white"
                      />
                    ) : (
                      <span className="material-symbols-outlined text-title-md text-on-accent-container" aria-hidden="true">
                        description
                      </span>
                    )}
                    <span className="font-label text-label-md text-on-accent-container truncate">
                      {attachedDoc.filename}
                      {attachedDoc.is_image && attachedDoc.width
                        ? ` (${attachedDoc.width}×${attachedDoc.height} · ${attachedDoc.char_count.toLocaleString()} chars)`
                        : ` (${attachedDoc.char_count.toLocaleString()} chars · recipe-draft-email-from-doc)`}
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      if (attachedDoc.preview_url) URL.revokeObjectURL(attachedDoc.preview_url);
                      setAttachedDoc(null);
                    }}
                    aria-label="Remove attached file"
                    className="inline-flex items-center justify-center w-6 h-6 rounded-full text-on-accent-container hover:bg-surface-container-lowest cursor-pointer"
                  >
                    <span className="material-symbols-outlined text-title-md" aria-hidden="true">
                      close
                    </span>
                  </button>
                </div>
              )}

              <div className="flex flex-col gap-gutter-xs">
                <label htmlFor="prompt-input" className="sr-only">
                  Email generation prompt
                </label>
                <textarea
                  id="prompt-input"
                  rows={3}
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  onPaste={handlePromptPaste}
                  placeholder="Describe who you're emailing, paste a screenshot (Ctrl+V), or drag & drop a doc or image here..."
                  className="w-full rounded DEFAULT border border-outline-variant bg-surface-container-low px-gutter-md py-3 font-body text-body-md text-on-surface placeholder:text-on-surface-variant focus:border-accent focus:bg-surface-container-lowest focus:ring-1 focus:ring-accent focus:outline-none transition-colors duration-state-change ease-state-change resize-y"
                />
              </div>

              <footer className="flex flex-wrap items-center justify-between gap-gutter-md">
                <div className="flex items-center gap-gutter-xs" role="group" aria-label="Draft tone">
                  <span className="font-label text-label-md text-on-surface-variant mr-1">
                    Tone:
                  </span>
                  {TONES.map((tone) => (
                    <button
                      key={tone}
                      type="button"
                      onClick={() => setSelectedTone(tone)}
                      className={`rounded-full px-3 py-1 font-label text-label-md transition-colors duration-state-change ease-state-change cursor-pointer ${
                        selectedTone === tone
                          ? "bg-primary text-on-primary"
                          : "bg-surface-container text-on-surface-variant hover:text-on-surface"
                      }`}
                    >
                      {tone}
                    </button>
                  ))}
                </div>

                <div className="flex flex-wrap items-center gap-gutter-sm">
                  <button
                    type="button"
                    disabled={isEditingAi || (!prompt.trim() && !attachedDoc)}
                    onClick={handleEditWithAgent}
                    className="inline-flex items-center justify-center gap-gutter-sm px-gutter-md py-2.5 rounded-full bg-accent-container text-on-accent-container border border-outline-variant font-label text-label-lg hover:opacity-90 disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent transition-opacity duration-state-change ease-state-change cursor-pointer"
                  >
                    <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                      edit_note
                    </span>
                    <span>{isEditingAi ? "Editing..." : "Edit Draft with AI"}</span>
                  </button>

                  <button
                    type="button"
                    disabled={isGenerating || (!prompt.trim() && !attachedDoc)}
                    onClick={() => handleGenerate("marketing")}
                    className="inline-flex items-center justify-center gap-gutter-sm px-gutter-md py-2.5 rounded-full bg-secondary text-on-secondary border border-outline-variant font-label text-label-lg hover:bg-surface-container-high disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent transition-colors duration-state-change ease-state-change cursor-pointer"
                  >
                    <span className="material-symbols-outlined text-title-lg text-accent" aria-hidden="true">
                      campaign
                    </span>
                    <span>
                      {isGenerating && generatingMode === "marketing"
                        ? "Drafting..."
                        : "Email for Marketing"}
                    </span>
                  </button>

                  <button
                    type="button"
                    disabled={isGenerating || (!prompt.trim() && !attachedDoc)}
                    onClick={() => handleGenerate("standard")}
                    className="inline-flex items-center justify-center gap-gutter-sm px-gutter-lg py-2.5 rounded-full bg-primary text-on-primary font-label text-label-lg hover:opacity-90 disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent transition-opacity duration-state-change ease-state-change cursor-pointer"
                  >
                    <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                      auto_awesome
                    </span>
                    <span>
                      {isGenerating && generatingMode === "standard"
                        ? "Generating..."
                        : "Generate Email"}
                    </span>
                  </button>
                </div>
              </footer>
            </article>

            {/* 2. Email Editing Box Card (Gmail-style compose window) */}
            {editorVisible && (
              <article className="bg-surface-container-lowest border border-outline-variant rounded-lg overflow-hidden flex flex-col shadow-sm">
                {/* Compose Window Title Bar */}
                <header className="bg-surface-container-low border-b border-surface-container-high px-gutter-lg py-2.5 flex items-center justify-between gap-gutter-sm">
                  <div className="flex items-center gap-gutter-sm flex-wrap">
                    <h2 className="font-title text-title-md text-on-surface">New Message</h2>
                    <span className="rounded-full bg-surface-container text-on-surface-variant px-2.5 py-0.5 font-label text-label-md">
                      {draftStatus}
                    </span>
                    {templateHtml !== null && (
                      <div className="inline-flex items-center rounded-full border border-outline-variant bg-surface-container p-0.5 ml-1">
                        <button
                          type="button"
                          onClick={() => setComposeViewMode("preview")}
                          className={`px-2.5 py-0.5 rounded-full font-label text-label-md cursor-pointer ${
                            composeViewMode === "preview"
                              ? "bg-surface-container-lowest text-on-surface shadow-sm"
                              : "text-on-surface-variant"
                          }`}
                        >
                          Preview
                        </button>
                        <button
                          type="button"
                          onClick={() => setComposeViewMode("html")}
                          className={`px-2.5 py-0.5 rounded-full font-label text-label-md cursor-pointer ${
                            composeViewMode === "html"
                              ? "bg-surface-container-lowest text-on-surface shadow-sm"
                              : "text-on-surface-variant"
                          }`}
                        >
                          Edit HTML
                        </button>
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-gutter-sm">
                    <span className="font-label text-label-sm text-on-surface-variant tabular-nums mr-1">
                      {wordCount} {wordCount === 1 ? "word" : "words"}
                    </span>
                    <button
                      type="button"
                      onClick={() => setEditorMinimized((m) => !m)}
                      aria-label="Minimize compose"
                      title="Minimize"
                      className="inline-flex items-center justify-center w-7 h-7 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
                    >
                      <span className="material-symbols-outlined text-title-md" aria-hidden="true">
                        minimize
                      </span>
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setEditorMinimized(false);
                        setEditorExpanded((e) => !e);
                      }}
                      aria-label="Expand compose"
                      title="Expand"
                      className="inline-flex items-center justify-center w-7 h-7 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
                    >
                      <span className="material-symbols-outlined text-title-md" aria-hidden="true">
                        open_in_full
                      </span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditorVisible(false)}
                      aria-label="Close compose"
                      title="Close"
                      className="inline-flex items-center justify-center w-7 h-7 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
                    >
                      <span className="material-symbols-outlined text-title-md" aria-hidden="true">
                        close
                      </span>
                    </button>
                  </div>
                </header>

                {!editorMinimized && (
                  <>
                    {/* Borderless Hairline To & Subject Rows */}
                    <div className="px-gutter-lg flex flex-col">
                      <div className="flex flex-wrap items-center gap-gutter-xs border-b border-surface-container-high py-2">
                        <label
                          htmlFor="email-to"
                          className="font-label text-label-lg text-on-surface-variant shrink-0 mr-1"
                        >
                          To
                        </label>

                        {recipients.map((addr) => (
                          <span
                            key={addr}
                            className="inline-flex items-center gap-1 rounded-full bg-accent-container text-on-accent-container border border-outline-variant px-2.5 py-0.5 font-label text-label-md"
                          >
                            <span>{addr}</span>
                            <button
                              type="button"
                              onClick={() => removeRecipient(addr)}
                              aria-label={`Remove ${addr}`}
                              className="inline-flex items-center justify-center rounded-full hover:bg-surface-container-lowest w-4 h-4 cursor-pointer"
                            >
                              <span className="material-symbols-outlined text-[14px]" aria-hidden="true">
                                close
                              </span>
                            </button>
                          </span>
                        ))}

                        <input
                          id="email-to"
                          type="text"
                          value={emailTo}
                          onChange={(e) => setEmailTo(e.target.value)}
                          onKeyDown={(e) => {
                            if (["Enter", ",", "Tab"].includes(e.key) && emailTo.trim()) {
                              e.preventDefault();
                              addRecipientsFromText(emailTo);
                            } else if (e.key === "Backspace" && !emailTo && recipients.length > 0) {
                              setRecipients((prev) => prev.slice(0, -1));
                            }
                          }}
                          onPaste={(e) => {
                            const text = e.clipboardData?.getData("text") || "";
                            if (/[\s,;\n]/.test(text.trim())) {
                              const parsed = parseEmailTokens(text);
                              if (parsed.length > 0) {
                                e.preventDefault();
                                setRecipients((prev) => mergeRecipientLists(prev, parsed));
                              }
                            }
                          }}
                          placeholder={
                            recipients.length > 0
                              ? "Add another email..."
                              : "recipient@company.com (press Enter or Add)"
                          }
                          inputMode="email"
                          className="flex-1 min-w-[180px] border-0 bg-transparent px-1 py-1 font-body text-body-md text-on-surface placeholder:text-on-surface-variant focus:ring-0 focus:outline-none"
                        />

                        <div className="flex items-center gap-gutter-xs shrink-0 ml-auto">
                          <button
                            type="button"
                            onClick={() => addRecipientsFromText(emailTo)}
                            title="Add recipient to list"
                            className="inline-flex items-center gap-0.5 rounded-full bg-secondary text-on-secondary border border-outline-variant px-2.5 py-1 font-label text-label-md hover:bg-surface-container-high cursor-pointer"
                          >
                            <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                              add
                            </span>
                            <span>Add</span>
                          </button>

                          <button
                            type="button"
                            onClick={() => setShowBulkPaste((v) => !v)}
                            title="Paste multiple emails or upload CSV"
                            className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 font-label text-label-md cursor-pointer ${
                              showBulkPaste
                                ? "bg-accent-container text-on-accent-container border-accent"
                                : "bg-surface-container text-on-surface-variant border-outline-variant hover:text-on-surface"
                            }`}
                          >
                            <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                              group_add
                            </span>
                            <span>Bulk{recipients.length > 0 ? ` (${recipients.length})` : ""}</span>
                          </button>

                          <span className="w-px h-4 bg-outline-variant mx-0.5" aria-hidden="true" />

                          <button
                            type="button"
                            onClick={() => setShowCc((v) => !v)}
                            className="font-label text-label-md text-on-surface-variant hover:text-on-surface cursor-pointer"
                          >
                            Cc
                          </button>
                          <button
                            type="button"
                            onClick={() => setShowBcc((v) => !v)}
                            className="font-label text-label-md text-on-surface-variant hover:text-on-surface cursor-pointer"
                          >
                            Bcc
                          </button>
                        </div>
                      </div>

                      {showBulkPaste && (
                        <div className="border-b border-surface-container-high py-3 flex flex-col gap-gutter-sm bg-surface-container-low -mx-gutter-lg px-gutter-lg">
                          <div className="flex flex-wrap items-center justify-between gap-gutter-sm">
                            <span className="font-label text-label-md text-on-surface">
                              Paste multiple emails (comma, space, or newline separated) or import a CSV/TXT file
                            </span>
                            <div className="flex items-center gap-gutter-xs">
                              <input
                                ref={bulkFileInputRef}
                                type="file"
                                accept=".csv,.txt"
                                hidden
                                onChange={(e) => handleUploadBulkList(e.target.files?.[0])}
                              />
                              <button
                                type="button"
                                onClick={() => bulkFileInputRef.current?.click()}
                                className="inline-flex items-center gap-1 rounded-full bg-surface-container-lowest border border-outline-variant px-2.5 py-1 font-label text-label-md text-on-surface hover:bg-surface-container cursor-pointer"
                              >
                                <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                                  upload_file
                                </span>
                                <span>Import CSV/TXT</span>
                              </button>
                              {recipients.length > 0 && (
                                <button
                                  type="button"
                                  onClick={() => setRecipients([])}
                                  className="font-label text-label-md text-error hover:underline px-2 cursor-pointer"
                                >
                                  Clear all
                                </button>
                              )}
                            </div>
                          </div>
                          <div className="flex flex-col sm:flex-row gap-gutter-sm">
                            <textarea
                              rows={2}
                              value={bulkPasteText}
                              onChange={(e) => setBulkPasteText(e.target.value)}
                              placeholder="alice@company.com, bob@company.com&#10;carol@company.com"
                              className="flex-1 rounded DEFAULT border border-outline-variant bg-surface-container-lowest px-3 py-2 font-body text-body-md text-on-surface placeholder:text-on-surface-variant focus:border-accent focus:outline-none resize-y"
                            />
                            <button
                              type="button"
                              onClick={() => {
                                const added = addRecipientsFromText(bulkPasteText, false);
                                if (added > 0) {
                                  setBulkPasteText("");
                                  setShowBulkPaste(false);
                                }
                              }}
                              className="self-end sm:self-stretch rounded-full bg-primary text-on-primary px-gutter-md py-2 font-label text-label-md hover:opacity-90 cursor-pointer shrink-0"
                            >
                              Add Recipients
                            </button>
                          </div>
                        </div>
                      )}

                      {getAllRecipients().length > 1 && (
                        <div className="border-b border-surface-container-high py-2 flex flex-wrap items-center justify-between gap-gutter-sm">
                          <span className="font-label text-label-md text-on-accent-container">
                            Bulk send mode ({getAllRecipients().length} recipients):
                          </span>
                          <div className="inline-flex items-center rounded-full border border-outline-variant bg-surface-container p-0.5">
                            <button
                              type="button"
                              onClick={() => setBulkMode("individual")}
                              className={`px-3 py-0.5 rounded-full font-label text-label-md cursor-pointer ${
                                bulkMode === "individual"
                                  ? "bg-surface-container-lowest text-on-surface shadow-sm"
                                  : "text-on-surface-variant"
                              }`}
                            >
                              Send individually
                            </button>
                            <button
                              type="button"
                              onClick={() => setBulkMode("group")}
                              className={`px-3 py-0.5 rounded-full font-label text-label-md cursor-pointer ${
                                bulkMode === "group"
                                  ? "bg-surface-container-lowest text-on-surface shadow-sm"
                                  : "text-on-surface-variant"
                              }`}
                            >
                              One group email
                            </button>
                          </div>
                        </div>
                      )}

                      {showCc && (
                        <div className="flex items-center gap-gutter-sm border-b border-surface-container-high py-2">
                          <label
                            htmlFor="email-cc"
                            className="font-label text-label-lg text-on-surface-variant shrink-0"
                          >
                            Cc
                          </label>
                          <input
                            id="email-cc"
                            type="email"
                            value={emailCc}
                            onChange={(e) => setEmailCc(e.target.value)}
                            placeholder="Add Cc recipients"
                            className="w-full border-0 bg-transparent px-1 py-1 font-body text-body-md text-on-surface placeholder:text-on-surface-variant focus:ring-0 focus:outline-none"
                          />
                        </div>
                      )}

                      {showBcc && (
                        <div className="flex items-center gap-gutter-sm border-b border-surface-container-high py-2">
                          <label
                            htmlFor="email-bcc"
                            className="font-label text-label-lg text-on-surface-variant shrink-0"
                          >
                            Bcc
                          </label>
                          <input
                            id="email-bcc"
                            type="email"
                            value={emailBcc}
                            onChange={(e) => setEmailBcc(e.target.value)}
                            placeholder="Add Bcc recipients"
                            className="w-full border-0 bg-transparent px-1 py-1 font-body text-body-md text-on-surface placeholder:text-on-surface-variant focus:ring-0 focus:outline-none"
                          />
                        </div>
                      )}

                      <div className="flex items-center gap-gutter-sm border-b border-surface-container-high py-2">
                        <label htmlFor="email-subject" className="sr-only">
                          Subject
                        </label>
                        <input
                          id="email-subject"
                          type="text"
                          value={emailSubject}
                          onChange={(e) => setEmailSubject(e.target.value)}
                          placeholder="Subject"
                          className="w-full border-0 bg-transparent px-0 py-1 font-body text-body-md text-on-surface placeholder:text-on-surface-variant focus:ring-0 focus:outline-none"
                        />
                      </div>
                    </div>

                    {/* Seamless Editable Email Body OR Styled HTML Template View */}
                    {templateHtml !== null ? (
                      composeViewMode === "preview" ? (
                        <div className="px-gutter-lg py-gutter-md">
                          <iframe
                            title="Compose template preview"
                            srcDoc={templateHtml}
                            className={`w-full rounded border border-outline-variant bg-white ${
                              editorExpanded ? "h-[560px]" : "h-[380px]"
                            }`}
                          />
                        </div>
                      ) : (
                        <div className="px-gutter-lg py-gutter-md">
                          <textarea
                            value={templateHtml}
                            onChange={(e) => setTemplateHtml(e.target.value)}
                            rows={16}
                            className="w-full rounded border border-outline-variant bg-surface-container-low p-3 font-mono text-label-md text-on-surface focus:border-accent focus:outline-none"
                          />
                        </div>
                      )
                    ) : (
                      <div
                        ref={editorRef}
                        contentEditable
                        suppressContentEditableWarning
                        onInput={syncWordCount}
                        data-placeholder="Write your email or generate one from the prompt above..."
                        role="textbox"
                        aria-multiline="true"
                        aria-label="Editable email body"
                        className={`${
                          editorExpanded ? "min-h-96" : "min-h-60"
                        } px-gutter-lg py-gutter-md font-body text-body-lg text-on-surface flex flex-col gap-gutter-sm`}
                      />
                    )}

                    {/* Outgoing Email File Attachments */}
                    {emailAttachments.length > 0 && (
                      <div className="px-gutter-lg pb-gutter-sm flex flex-wrap gap-gutter-xs">
                        {emailAttachments.map((att, idx) => (
                          <div
                            key={`${att.filename}-${idx}`}
                            className="inline-flex items-center gap-gutter-xs rounded-full border border-outline-variant bg-surface-container px-3 py-1 font-label text-label-md text-on-surface"
                          >
                            <span className="material-symbols-outlined text-title-md text-accent" aria-hidden="true">
                              attach_file
                            </span>
                            <span className="max-w-48 truncate">{att.filename}</span>
                            <span className="text-on-surface-variant">
                              ({Math.max(1, Math.round(att.size / 1024))} KB)
                            </span>
                            <button
                              type="button"
                              onClick={() =>
                                setEmailAttachments((prev) => prev.filter((_, i) => i !== idx))
                              }
                              aria-label={`Remove ${att.filename}`}
                              className="inline-flex items-center justify-center w-5 h-5 rounded-full text-on-surface-variant hover:text-error cursor-pointer"
                            >
                              <span className="material-symbols-outlined text-label-lg" aria-hidden="true">
                                close
                              </span>
                            </button>
                          </div>
                        ))}
                      </div>
                    )}

                    {/* Bottom Formatting Pill Toolbar */}
                    {showFormatting && (
                      <div className="px-gutter-lg pb-gutter-sm overflow-x-auto">
                        <div
                          role="toolbar"
                          aria-label="Email formatting toolbar"
                          className="inline-flex items-center gap-1 rounded-full bg-surface-container border border-outline-variant px-gutter-md py-1.5 shrink-0"
                        >
                          <div className="relative inline-flex items-center">
                            <select
                              aria-label="Font family"
                              onChange={(e) => execFormat("fontName", e.target.value)}
                              className="appearance-none bg-none bg-transparent border-0 pr-5 pl-2 py-1 rounded-full font-label text-label-md text-on-surface hover:bg-surface-container-high focus:ring-0 cursor-pointer"
                            >
                              <option value="Instrument Sans, sans-serif">Sans Serif</option>
                              <option value="Georgia, serif">Serif</option>
                              <option value="Spline Sans Mono, monospace">Monospace</option>
                            </select>
                            <span
                              className="material-symbols-outlined text-title-md text-on-surface-variant pointer-events-none -ml-4"
                              aria-hidden="true"
                            >
                              arrow_drop_down
                            </span>
                          </div>

                          <span className="w-px h-4 bg-outline-variant mx-1" aria-hidden="true" />

                          <div className="relative inline-flex items-center">
                            <select
                              aria-label="Text size"
                              onChange={(e) => execFormat("fontSize", e.target.value)}
                              className="appearance-none bg-none bg-transparent border-0 pr-5 pl-2 py-1 rounded-full font-label text-label-md text-on-surface hover:bg-surface-container-high focus:ring-0 cursor-pointer"
                            >
                              <option value="3">TT Normal</option>
                              <option value="2">TT Small</option>
                              <option value="4">TT Large</option>
                              <option value="5">TT Huge</option>
                            </select>
                            <span
                              className="material-symbols-outlined text-title-md text-on-surface-variant pointer-events-none -ml-4"
                              aria-hidden="true"
                            >
                              arrow_drop_down
                            </span>
                          </div>

                          <span className="w-px h-4 bg-outline-variant mx-1" aria-hidden="true" />

                          {[
                            { cmd: "bold", icon: "format_bold", label: "Bold" },
                            { cmd: "italic", icon: "format_italic", label: "Italic" },
                            { cmd: "underline", icon: "format_underlined", label: "Underline" },
                          ].map((b) => (
                            <button
                              key={b.cmd}
                              type="button"
                              onMouseDown={(e) => {
                                e.preventDefault();
                                execFormat(b.cmd);
                              }}
                              aria-label={b.label}
                              title={b.label}
                              className="inline-flex items-center justify-center w-8 h-8 rounded-full text-on-surface hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
                            >
                              <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                                {b.icon}
                              </span>
                            </button>
                          ))}

                          <div className="relative inline-flex items-center">
                            <select
                              aria-label="Text color"
                              onChange={(e) => execFormat("foreColor", e.target.value)}
                              className="appearance-none bg-none bg-transparent border-0 pr-5 pl-2 py-1 rounded-full font-label text-label-md text-on-surface hover:bg-surface-container-high focus:ring-0 cursor-pointer"
                            >
                              <option value="#1A1A1F">A Default</option>
                              <option value="#2563EB">A Cobalt</option>
                              <option value="#64646D">A Muted</option>
                              <option value="#0F8A52">A Green</option>
                            </select>
                            <span
                              className="material-symbols-outlined text-title-md text-on-surface-variant pointer-events-none -ml-4"
                              aria-hidden="true"
                            >
                              arrow_drop_down
                            </span>
                          </div>

                          <span className="w-px h-4 bg-outline-variant mx-1" aria-hidden="true" />

                          <div className="relative inline-flex items-center">
                            <span
                              className="material-symbols-outlined text-title-lg text-on-surface pl-1 pointer-events-none"
                              aria-hidden="true"
                            >
                              format_align_left
                            </span>
                            <select
                              aria-label="Text alignment"
                              onChange={(e) => execFormat(e.target.value)}
                              className="appearance-none bg-none bg-transparent border-0 pr-5 pl-1 py-1 rounded-full font-label text-label-md text-on-surface hover:bg-surface-container-high focus:ring-0 cursor-pointer"
                            >
                              <option value="justifyLeft">Left</option>
                              <option value="justifyCenter">Center</option>
                              <option value="justifyRight">Right</option>
                              <option value="justifyFull">Justify</option>
                            </select>
                            <span
                              className="material-symbols-outlined text-title-md text-on-surface-variant pointer-events-none -ml-4"
                              aria-hidden="true"
                            >
                              arrow_drop_down
                            </span>
                          </div>

                          {[
                            { cmd: "insertOrderedList", icon: "format_list_numbered", label: "Numbered list" },
                            { cmd: "insertUnorderedList", icon: "format_list_bulleted", label: "Bulleted list" },
                            { cmd: "outdent", icon: "format_indent_decrease", label: "Decrease indent" },
                            { cmd: "indent", icon: "format_indent_increase", label: "Increase indent" },
                            { cmd: "formatBlock", val: "blockquote", icon: "format_quote", label: "Quote" },
                            { cmd: "removeFormat", icon: "format_clear", label: "Clear formatting" },
                          ].map((b) => (
                            <button
                              key={b.icon}
                              type="button"
                              onMouseDown={(e) => {
                                e.preventDefault();
                                execFormat(b.cmd, b.val || null);
                              }}
                              aria-label={b.label}
                              title={b.label}
                              className="inline-flex items-center justify-center w-8 h-8 rounded-full text-on-surface hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
                            >
                              <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                                {b.icon}
                              </span>
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Bottom Action Bar */}
                    <footer className="px-gutter-lg pb-gutter-lg pt-gutter-xs flex flex-wrap items-center justify-between gap-gutter-md">
                      <div className="flex flex-wrap items-center gap-gutter-sm">
                        <button
                          type="button"
                          disabled={isSending}
                          onClick={handleSendEmail}
                          className="inline-flex items-center justify-center gap-gutter-sm px-gutter-lg py-2 rounded-full bg-primary text-on-primary font-label text-label-lg hover:opacity-90 disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent transition-opacity duration-state-change ease-state-change cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                            send
                          </span>
                          <span>
                            {isSending
                              ? "Sending..."
                              : getAllRecipients().length > 1
                                ? `Send Bulk (${getAllRecipients().length})`
                                : "Send Email"}
                          </span>
                        </button>

                        <button
                          type="button"
                          disabled={isHumanizing}
                          onClick={handleHumanize}
                          className="inline-flex items-center justify-center gap-gutter-sm px-gutter-md py-2 rounded-full bg-secondary text-on-secondary border border-outline-variant font-label text-label-lg hover:bg-surface-container-high disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent transition-colors duration-state-change ease-state-change cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                            psychology
                          </span>
                          <span>{isHumanizing ? "Humanizing..." : "Humanize Email"}</span>
                        </button>

                        <button
                          type="button"
                          disabled={isSavingDraft}
                          onClick={handleSaveAsDraft}
                          className="inline-flex items-center justify-center gap-gutter-sm px-gutter-md py-2 rounded-full bg-surface-container-lowest text-on-surface border border-outline-variant font-label text-label-lg hover:bg-surface-container-high disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent transition-colors duration-state-change ease-state-change cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                            bookmark_add
                          </span>
                          <span>{isSavingDraft ? "Saving..." : "Save as Draft"}</span>
                        </button>

                        <span className="w-px h-5 bg-outline-variant mx-1" aria-hidden="true" />

                        <button
                          type="button"
                          onClick={() => setShowFormatting((v) => !v)}
                          aria-label="Toggle formatting options"
                          title="Formatting options"
                          className={`inline-flex items-center justify-center w-8 h-8 rounded font-label text-label-md transition-opacity duration-state-change ease-state-change cursor-pointer ${
                            showFormatting
                              ? "bg-accent-container text-on-accent-container"
                              : "text-on-surface-variant hover:bg-surface-container-high"
                          }`}
                        >
                          <span>Aa</span>
                        </button>
                        <input
                          ref={attachInputRef}
                          type="file"
                          multiple
                          hidden
                          onChange={(e) => handlePickEmailAttachments(e.target.files)}
                        />
                        <button
                          type="button"
                          onClick={() => attachInputRef.current?.click()}
                          aria-label="Attach files to send"
                          title="Attach files to send"
                          className="inline-flex items-center justify-center w-8 h-8 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                            attach_file
                          </span>
                        </button>
                        <button
                          type="button"
                          onClick={handleInsertLink}
                          aria-label="Insert link"
                          title="Insert link"
                          className="inline-flex items-center justify-center w-8 h-8 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
                        >
                          <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                            link
                          </span>
                        </button>
                      </div>

                      <button
                        type="button"
                        onClick={() => handleDiscardDraft()}
                        aria-label="Discard draft"
                        title="Discard draft"
                        className="inline-flex items-center justify-center w-8 h-8 rounded-full text-on-surface-variant hover:text-error hover:bg-surface-container-high transition-colors duration-state-change ease-state-change cursor-pointer"
                      >
                        <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                          delete_outline
                        </span>
                      </button>
                    </footer>
                  </>
                )}
              </article>
            )}
          </>
        )}

        {/* DRAFTS VIEW */}
        {activeNav === "drafts" && (
          <section className="bg-surface-container-lowest border border-outline-variant rounded-lg p-gutter-lg flex flex-col gap-gutter-md">
            <header className="flex items-center justify-between">
              <h2 className="font-title text-title-lg text-on-surface">
                Saved Drafts ({pendingDrafts.length})
              </h2>
              <button
                type="button"
                onClick={refreshData}
                className="rounded-full bg-surface-container px-3 py-1 font-label text-label-md text-on-surface-variant hover:text-on-surface cursor-pointer"
              >
                Refresh
              </button>
            </header>

            {pendingDrafts.length === 0 ? (
              <p className="font-body text-body-md text-on-surface-variant py-6 text-center">
                No pending drafts yet. Generate an email in Compose to create one.
              </p>
            ) : (
              <div className="flex flex-col gap-gutter-sm">
                {pendingDrafts.map((d) => (
                  <div
                    key={d.id}
                    className="rounded DEFAULT border border-outline-variant bg-surface-container-low p-gutter-md flex flex-col sm:flex-row sm:items-center justify-between gap-gutter-md"
                  >
                    <div className="flex flex-col gap-1 min-w-0">
                      <div className="font-title text-title-md text-on-surface truncate">
                        {d.subject}
                      </div>
                      <div className="font-label text-label-md text-on-surface-variant">
                        To: {d.to_email} · Updated {d.updated_at}
                      </div>
                    </div>
                    <div className="flex items-center gap-gutter-sm shrink-0">
                      <button
                        type="button"
                        onClick={() => openDraftInCompose(d)}
                        className="rounded-full bg-primary text-on-primary px-gutter-md py-1.5 font-label text-label-md cursor-pointer"
                      >
                        Open in Compose
                      </button>
                      <button
                        type="button"
                        onClick={() => handleDiscardDraft(d.id)}
                        className="rounded-full bg-secondary text-on-secondary border border-outline-variant px-gutter-md py-1.5 font-label text-label-md hover:text-error cursor-pointer"
                      >
                        Discard
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        {/* SENT VIEW */}
        {activeNav === "sent" && (
          <section className="bg-surface-container-lowest border border-outline-variant rounded-lg p-gutter-lg flex flex-col gap-gutter-md">
            <h2 className="font-title text-title-lg text-on-surface">
              Sent Emails ({sentDrafts.length})
            </h2>
            {sentDrafts.length === 0 ? (
              <p className="font-body text-body-md text-on-surface-variant py-6 text-center">
                No sent emails recorded yet.
              </p>
            ) : (
              <div className="flex flex-col gap-gutter-sm">
                {sentDrafts.map((d) => (
                  <div
                    key={d.id}
                    className="rounded DEFAULT border border-outline-variant bg-surface-container-low p-gutter-md flex flex-col gap-1"
                  >
                    <div className="flex items-center justify-between gap-gutter-sm">
                      <span className="font-title text-title-md text-on-surface">
                        {d.subject}
                      </span>
                      <span className="rounded-full bg-accent-container text-on-accent-container px-2.5 py-0.5 font-label text-label-md">
                        Sent
                      </span>
                    </div>
                    <div className="font-label text-label-md text-on-surface-variant">
                      To: {d.to_email} · {d.updated_at}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        {/* TEMPLATES VIEW */}
        {activeNav === "templates" && (
          <section className="grid grid-cols-1 lg:grid-cols-12 gap-gutter-lg items-start">
            {/* Left Column: Template List & Filters */}
            <div className="lg:col-span-5 bg-surface-container-lowest border border-outline-variant rounded-lg p-gutter-lg flex flex-col gap-gutter-md">
              <div className="flex items-center justify-between gap-gutter-sm">
                <h2 className="font-title text-title-lg text-on-surface">
                  Email Templates ({templatesList.length})
                </h2>
              </div>

              <div className="flex flex-wrap items-center gap-gutter-xs">
                {["basic", "basic-full", "plain", "all"].map((st) => (
                  <button
                    key={st}
                    type="button"
                    onClick={() => setTemplateStyleFilter(st)}
                    className={`rounded-full px-3 py-1 font-label text-label-md cursor-pointer ${
                      templateStyleFilter === st
                        ? "bg-primary text-on-primary"
                        : "bg-surface-container text-on-surface-variant hover:text-on-surface"
                    }`}
                  >
                    {st === "all" ? "All Styles" : st}
                  </button>
                ))}
              </div>

              <input
                type="search"
                value={templateSearch}
                onChange={(e) => setTemplateSearch(e.target.value)}
                placeholder="Search templates (welcome, invoice, dunning...)"
                className="w-full rounded DEFAULT border border-outline-variant bg-surface-container-low px-3 py-2 font-body text-body-md text-on-surface placeholder:text-on-surface-variant focus:border-accent focus:outline-none"
              />

              <div className="flex flex-col gap-gutter-xs max-h-[540px] overflow-y-auto pr-1">
                {templatesList
                  .filter((t) => {
                    if (templateStyleFilter !== "all" && t.style !== templateStyleFilter) {
                      return false;
                    }
                    if (templateSearch.trim()) {
                      const q = templateSearch.trim().toLowerCase();
                      return (
                        t.name.toLowerCase().includes(q) ||
                        t.slug.toLowerCase().includes(q) ||
                        t.text_preview.toLowerCase().includes(q)
                      );
                    }
                    return true;
                  })
                  .map((t) => {
                    const isSelected = selectedTemplate?.id === t.id;
                    return (
                      <button
                        key={t.id}
                        type="button"
                        onClick={() => selectTemplatePreview(t.id)}
                        className={`text-left rounded DEFAULT border p-3 flex flex-col gap-1 transition-colors duration-state-change ease-state-change cursor-pointer ${
                          isSelected
                            ? "border-accent bg-accent-container/40"
                            : "border-outline-variant bg-surface-container-low hover:bg-surface-container"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-title text-title-md text-on-surface">
                            {t.name}
                          </span>
                          <span className="rounded-full bg-surface-container text-on-surface-variant px-2 py-0.5 font-label text-label-sm">
                            {t.style}
                          </span>
                        </div>
                        <p className="font-body text-label-md text-on-surface-variant line-clamp-2">
                          {t.text_preview || "HTML email template"}
                        </p>
                      </button>
                    );
                  })}
                {templatesList.length === 0 && (
                  <p className="font-body text-body-md text-on-surface-variant py-6 text-center">
                    No templates found in frontend/email_templates/.
                  </p>
                )}
              </div>
            </div>

            {/* Right Column: Live Template Preview + Use This Template Button */}
            <div className="lg:col-span-7 bg-surface-container-lowest border border-outline-variant rounded-lg p-gutter-lg flex flex-col gap-gutter-md">
              {loadingTemplate ? (
                <div className="py-24 text-center font-body text-body-md text-on-surface-variant">
                  Loading template preview...
                </div>
              ) : selectedTemplate ? (
                <>
                  <header className="flex flex-wrap items-center justify-between gap-gutter-sm border-b border-outline-variant pb-3">
                    <div className="flex flex-col gap-0.5">
                      <div className="flex items-center gap-2">
                        <h3 className="font-title text-title-lg text-on-surface">
                          {selectedTemplate.name}
                        </h3>
                        <span className="rounded-full bg-accent-container text-on-accent-container px-2.5 py-0.5 font-label text-label-md">
                          {selectedTemplate.style}
                        </span>
                      </div>
                      <span className="font-label text-label-md text-on-surface-variant">
                        Subject: {selectedTemplate.subject_hint}
                      </span>
                    </div>

                    <div className="inline-flex items-center rounded-full border border-outline-variant bg-surface-container p-0.5">
                      <button
                        type="button"
                        onClick={() => setTemplatePreviewTab("visual")}
                        className={`px-3 py-1 rounded-full font-label text-label-md cursor-pointer ${
                          templatePreviewTab === "visual"
                            ? "bg-surface-container-lowest text-on-surface shadow-sm"
                            : "text-on-surface-variant"
                        }`}
                      >
                        Visual Preview
                      </button>
                      <button
                        type="button"
                        onClick={() => setTemplatePreviewTab("text")}
                        className={`px-3 py-1 rounded-full font-label text-label-md cursor-pointer ${
                          templatePreviewTab === "text"
                            ? "bg-surface-container-lowest text-on-surface shadow-sm"
                            : "text-on-surface-variant"
                        }`}
                      >
                        Plain Text
                      </button>
                    </div>
                  </header>

                  {selectedTemplate.placeholders?.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-label text-label-md text-on-surface-variant mr-1">
                        Variables:
                      </span>
                      {selectedTemplate.placeholders.map((ph) => (
                        <span
                          key={ph}
                          className="rounded bg-surface-container px-2 py-0.5 font-mono text-label-sm text-on-surface"
                        >
                          {ph}
                        </span>
                      ))}
                    </div>
                  )}

                  {templatePreviewTab === "visual" ? (
                    <iframe
                      title={`Preview of ${selectedTemplate.name}`}
                      srcDoc={selectedTemplate.html}
                      className="w-full h-[460px] rounded border border-outline-variant bg-white"
                    />
                  ) : (
                    <pre className="w-full h-[460px] overflow-auto rounded border border-outline-variant bg-surface-container-low p-4 font-mono text-label-md text-on-surface whitespace-pre-wrap">
                      {selectedTemplate.text}
                    </pre>
                  )}

                  <footer className="flex items-center justify-between gap-gutter-md pt-2">
                    <span className="font-body text-label-md text-on-surface-variant">
                      Loads into Compose so you can edit manually or ask the AI agent to fill it from a prompt/document.
                    </span>
                    <button
                      type="button"
                      onClick={handleUseSelectedTemplate}
                      className="inline-flex items-center gap-gutter-sm rounded-full bg-primary text-on-primary px-gutter-lg py-2.5 font-label text-label-lg hover:opacity-90 shrink-0 cursor-pointer"
                    >
                      <span className="material-symbols-outlined text-title-lg" aria-hidden="true">
                        edit_document
                      </span>
                      <span>Use this template</span>
                    </button>
                  </footer>
                </>
              ) : (
                <div className="py-24 text-center font-body text-body-md text-on-surface-variant">
                  Select a template on the left to preview it.
                </div>
              )}
            </div>
          </section>
        )}
      </main>
    </div>
  );
}
