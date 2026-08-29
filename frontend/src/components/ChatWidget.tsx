import { useRef, useState } from "react";
import { sendChatMessage, type ChatMessage } from "../api/chat";

export default function ChatWidget() {
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  async function handleSend() {
    const text = input.trim();
    if (!text || sending) return;
    setError(null);
    const nextMessages: ChatMessage[] = [...messages, { role: "user", text }];
    setMessages(nextMessages);
    setInput("");
    setSending(true);
    try {
      const reply = await sendChatMessage(text, messages);
      setMessages([...nextMessages, { role: "assistant", text: reply }]);
      setTimeout(() => bottomRef.current?.scrollIntoView({ behavior: "smooth" }), 50);
    } catch (e: unknown) {
      const detail = e && typeof e === "object" && "response" in e ? (e as { response?: { data?: { detail?: string } } }).response?.data?.detail : undefined;
      setError(detail || "Chat request failed.");
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="chat-widget">
      {open && (
        <div className="chat-panel">
          <div className="chat-header">
            <span>Ask about your finances</span>
            <button className="secondary" onClick={() => setOpen(false)}>
              &times;
            </button>
          </div>
          <div className="chat-messages">
            {messages.length === 0 && (
              <p className="empty">
                Try: "What did I spend on groceries in January 2024?" or "Summarize this quarter." Answers are grounded in your real
                (redacted) data via tool calls -- nothing here is guessed.
              </p>
            )}
            {messages.map((m, i) => (
              <div key={i} className={`chat-bubble chat-bubble-${m.role}`}>
                {m.text}
              </div>
            ))}
            {sending && <div className="chat-bubble chat-bubble-assistant empty">Thinking...</div>}
            {error && <div className="chat-bubble chat-bubble-error">{error}</div>}
            <div ref={bottomRef} />
          </div>
          <div className="chat-input-row">
            <input
              placeholder="Ask a question..."
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleSend();
              }}
              style={{ flex: 1 }}
            />
            <button onClick={handleSend} disabled={sending || !input.trim()}>
              Send
            </button>
          </div>
        </div>
      )}
      <button className="chat-toggle" onClick={() => setOpen((o) => !o)}>
        {open ? "Close" : "Chat"}
      </button>
    </div>
  );
}
