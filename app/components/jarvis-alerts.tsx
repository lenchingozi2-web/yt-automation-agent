"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Bell, BellRing, ExternalLink, LoaderCircle, Mic, Send, Volume2, X } from "lucide-react";
import { toSafeMessage } from "../../src/lib/studio";

type JarvisAlert = {
  id: string;
  severity: string;
  title: string;
  spoken_summary: string;
  action_url?: string | null;
  needs_reply: boolean;
  status: string;
  user_reply?: string | null;
  created_at: string;
};

type Props = {
  request: <T>(path: string, init?: RequestInit) => Promise<T>;
};

/** Plain-speech version of an alert summary for the Web Speech API. */
function speakable(text: string): string {
  return String(text || "")
    .replace(/\[Jarvis\]/gi, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/[*_`#>]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function urlBase64ToUint8Array(base64: string): Uint8Array {
  const padding = "=".repeat((4 - (base64.length % 4)) % 4);
  const normalized = (base64 + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(normalized);
  return Uint8Array.from(raw, (ch) => ch.charCodeAt(0));
}

export function JarvisAlerts({ request }: Props) {
  const [alerts, setAlerts] = useState<JarvisAlert[]>([]);
  const [openAlert, setOpenAlert] = useState<JarvisAlert | null>(null);
  const [reply, setReply] = useState("");
  const [enableState, setEnableState] = useState<"idle" | "working" | "enabled" | "denied" | "unsupported" | "unconfigured" | "error">("idle");
  const [enableNote, setEnableNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [listening, setListening] = useState(false);
  const recognitionRef = useRef<{ stop: () => void } | null>(null);

  const speak = useCallback((alert: JarvisAlert) => {
    try {
      const utterance = new SpeechSynthesisUtterance(speakable(alert.spoken_summary || alert.title));
      utterance.rate = 1;
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(utterance);
    } catch {
      setNote("Voice playback is unavailable in this browser. Read the alert text in the card below.");
    }
  }, []);

  const load = useCallback(async () => {
    const res = await request<{ ok: true; alerts: JarvisAlert[] }>("/api/jarvis/alerts");
    setAlerts(res.alerts || []);
    return res.alerts || [];
  }, [request]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const params = new URLSearchParams(window.location.search);
        const wanted = params.get("jarvisAlert") || params.get("jarvis_alert");
        const rows = await load();
        if (cancelled || !wanted) return;
        const found = rows.find((row) => row.id === wanted);
        if (found) {
          setOpenAlert(found);
          speak(found);
        }
      } catch {
        /* Alerts are decorative on the dashboard; the panel surfaces its own errors. */
      }
    })();
    return () => { cancelled = true; };
  }, [load, speak]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
      if (!supported) {
        setEnableState("unsupported");
        return;
      }
      if (Notification.permission === "granted") {
        navigator.serviceWorker.getRegistration().then(async (registration) => {
          const subscription = await registration?.pushManager.getSubscription();
          if (subscription) setEnableState("enabled");
        }).catch(() => undefined);
      }
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  async function enableAlerts() {
    setEnableState("working");
    setEnableNote("");
    try {
      if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
        setEnableState("unsupported");
        setEnableNote("This browser does not support Web Push. Open LenxiQ Studio in Chrome on Android to enable Jarvis alerts.");
        return;
      }
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        setEnableState("denied");
        setEnableNote("Notification permission was not granted. Allow notifications for LenxiQ Studio in your browser settings, then tap Enable again.");
        return;
      }
      const vapid = await (await fetch("/api/jarvis/push/vapid-public", { cache: "no-store" })).json() as { publicKey?: string; configured?: boolean };
      if (!vapid.publicKey) {
        setEnableState("unconfigured");
        setEnableNote("Web Push keys are not configured on the Studio server yet. Jarvis alerts will still appear here in the panel.");
        return;
      }
      const registration = await navigator.serviceWorker.register("/sw.js");
      await navigator.serviceWorker.ready;
      const subscription = await registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(vapid.publicKey).buffer as ArrayBuffer,
      });
      await request("/api/jarvis/alerts", {
        method: "POST",
        body: JSON.stringify({ subscription: subscription.toJSON(), device_label: "Studio PWA (Android)" }),
      });
      setEnableState("enabled");
      setEnableNote("Jarvis alerts are on for this device. Priority updates from Jarvis will arrive as push notifications.");
    } catch (failure) {
      setEnableState("error");
      setEnableNote(toSafeMessage(failure, "Could not enable Jarvis alerts."));
    }
  }

  function startMicReply() {
    const SpeechRecognitionCtor = (window as unknown as {
      SpeechRecognition?: new () => {
        lang: string; interimResults: boolean;
        onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
        onerror: (() => void) | null; onend: (() => void) | null;
        start: () => void; stop: () => void;
      };
      webkitSpeechRecognition?: new () => {
        lang: string; interimResults: boolean;
        onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
        onerror: (() => void) | null; onend: (() => void) | null;
        start: () => void; stop: () => void;
      };
    }).SpeechRecognition || (window as unknown as { webkitSpeechRecognition?: never }).webkitSpeechRecognition;
    if (!SpeechRecognitionCtor) {
      setNote("Voice typing is not supported in this browser. Type your reply below.");
      return;
    }
    try {
      const recognition = new SpeechRecognitionCtor();
      recognitionRef.current = recognition;
      recognition.lang = "en-NG";
      recognition.interimResults = false;
      recognition.onresult = (event) => {
        const transcript = event.results[0]?.[0]?.transcript || "";
        if (transcript) setReply((current) => `${current}${current ? " " : ""}${transcript}`.trim());
      };
      recognition.onerror = () => setListening(false);
      recognition.onend = () => setListening(false);
      setListening(true);
      recognition.start();
    } catch {
      setListening(false);
      setNote("Voice typing could not start. Type your reply below.");
    }
  }

  async function sendReply() {
    if (!openAlert || !reply.trim()) return;
    setBusy(true);
    setNote("");
    try {
      await request("/api/jarvis/alerts", { method: "PATCH", body: JSON.stringify({ id: openAlert.id, reply: reply.trim() }) });
      setNote("Reply saved. Jarvis will pick it up on the next pass.");
      setReply("");
      setOpenAlert(null);
      await load();
    } catch (failure) {
      setNote(toSafeMessage(failure, "Could not save your reply."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="jarvis-alerts-row">
        <button
          type="button"
          className="button button-primary jarvis-alerts-enable"
          disabled={enableState === "working" || enableState === "enabled"}
          onClick={() => void enableAlerts()}
        >
          {enableState === "working"
            ? <LoaderCircle size={14} className="spinner" />
            : enableState === "enabled" ? <BellRing size={14} /> : <Bell size={14} />}
          <span>{enableState === "enabled" ? "Jarvis Alerts On" : "Enable Jarvis Alerts"}</span>
        </button>
        <span className="jarvis-alerts-count">
          {alerts.length ? `${alerts.length} active alert${alerts.length === 1 ? "" : "s"}` : "No active alerts"}
        </span>
      </div>
      {enableNote && <p className="jarvis-note" role="status">{enableNote}</p>}
      {enableState === "unsupported" && (
        <p className="jarvis-note">Web Push needs Chrome on Android (install LenxiQ Studio to the home screen, then enable alerts).</p>
      )}
      {alerts.length > 0 && (
        <div className="jarvis-alert-list">
          {alerts.map((alert) => (
            <button
              key={alert.id}
              type="button"
              className="jarvis-alert-chip"
              onClick={() => { setOpenAlert(alert); speak(alert); }}
            >
              <span className={`jarvis-severity jarvis-severity-${alert.severity}`}>{alert.severity}</span>
              <span>{alert.title}</span>
            </button>
          ))}
        </div>
      )}

      {openAlert && (
        <div className="jarvis-alert-drawer-backdrop" role="presentation" onClick={() => setOpenAlert(null)}>
          <section
            className="jarvis-alert-drawer panel"
            role="dialog"
            aria-modal="true"
            aria-labelledby="jarvis-alert-title"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="jarvis-alert-drawer-head">
              <span className={`jarvis-severity jarvis-severity-${openAlert.severity}`}>{openAlert.severity}</span>
              <h3 id="jarvis-alert-title">{openAlert.title}</h3>
              <button type="button" className="button button-quiet" aria-label="Close alert" onClick={() => setOpenAlert(null)}>
                <X size={16} />
              </button>
            </div>
            <p className="jarvis-alert-summary">{openAlert.spoken_summary}</p>
            <div className="jarvis-alert-actions">
              <button type="button" className="button button-secondary" onClick={() => speak(openAlert)}>
                <Volume2 size={14} /><span>Play voice</span>
              </button>
              {openAlert.action_url && (
                <a className="button button-primary" href={openAlert.action_url} target="_blank" rel="noreferrer">
                  <ExternalLink size={14} /><span>Open action link</span>
                </a>
              )}
            </div>
            <label className="jarvis-alert-reply-label" htmlFor="jarvis-alert-reply">Reply to Jarvis</label>
            <div className="jarvis-alert-reply-row">
              <input
                id="jarvis-alert-reply"
                type="text"
                value={reply}
                disabled={busy}
                onChange={(event) => setReply(event.target.value)}
                onKeyDown={(event) => { if (event.key === "Enter") void sendReply(); }}
                placeholder="Type or dictate your reply…"
              />
              <button type="button" className="button button-secondary" aria-label="Dictate reply" onClick={startMicReply} disabled={busy || listening}>
                {listening ? <LoaderCircle size={14} className="spinner" /> : <Mic size={14} />}
              </button>
              <button type="button" className="button button-primary" onClick={() => void sendReply()} disabled={busy || !reply.trim()}>
                {busy ? <LoaderCircle size={14} className="spinner" /> : <Send size={14} />}
                <span>Send</span>
              </button>
            </div>
            {listening && <p className="jarvis-note">Listening… speak your reply.</p>}
            {note && <p className="jarvis-note" role="status">{note}</p>}
          </section>
        </div>
      )}
    </>
  );
}
