"use client";

import { useEffect, useRef, useState } from "react";
import { API } from "@/lib/api";

type Msg = {
  role: "user" | "assistant";
  content: string;
  suggestions?: string[];
};

type ChatApiResponse = {
  answer?: unknown;
  response?: unknown;
  content?: unknown;
  message?: string | { content?: unknown } | null;
  reply?: unknown;
  choices?: { message?: { content?: unknown } }[];
  suggestions?: unknown;
};

const SUGGESTIONS = [
  "Cheapest flight Delhi to Mumbai next week?",
  "How are fares trending today?",
  "What is the AeroIndex now?",
  "Compare airfare between Delhi and Bengaluru.",
];

type FareReplyEntry = {
  source: string;
  price: string;
  flight: string;
  departure: string;
  arrival: string;
};

function parseFareEntry(line: string): FareReplyEntry | undefined {
  const [providerFare, ...details] = line
    .replace(/^\s*[-*]\s*/, "")
    .split(/\s*\|\s*/);
  const match = providerFare?.match(/^(.+?):\s*(₹\s*[\d,]+(?:\.\d{1,2})?)$/);
  if (!match) return undefined;

  const value = (label: string) =>
    details
      .find((detail) => detail.toLocaleLowerCase().startsWith(`${label}:`))
      ?.slice(label.length + 1)
      .trim();
  const flight = value("flight");
  const departure = value("departure");
  const arrival = value("arrival");

  if (!flight || !departure || !arrival) return undefined;

  return {
    source: match[1].trim(),
    price: match[2].replace(/\s+/g, ""),
    flight,
    departure,
    arrival,
  };
}

function renderFareEntry(
  fare: FareReplyEntry,
  key: string,
  best = false
) {
  return (
    <div className={`reply-fare-entry ${best ? "best" : ""}`} key={key}>
      <div className="reply-fare-carrier">
        <strong>{fare.source}</strong>
        <span>{fare.flight}</span>
      </div>
      <div className="reply-fare-times">
        <span className="reply-fare-time">
          <strong>{fare.departure}</strong>
          <small>DEPARTURE</small>
        </span>
        <span className="reply-fare-path" aria-hidden="true">
          <i />
          ✈
          <i />
        </span>
        <span className="reply-fare-time">
          <strong>{fare.arrival}</strong>
          <small>ARRIVAL</small>
        </span>
      </div>
      <strong className="reply-fare-price">{fare.price}</strong>
    </div>
  );
}

function formatInline(text: string) {
  return text
    .split(/(\*\*[^*]+\*\*|`[^`]+`|₹\s*[\d,]+(?:\.\d{1,2})?)/g)
    .map((part, index) => {
      if (part.startsWith("**") && part.endsWith("**")) {
        return (
          <strong className="reply-emphasis" key={index}>
            {part.slice(2, -2)}
          </strong>
        );
      }

      if (part.startsWith("`") && part.endsWith("`")) {
        return (
          <code className="reply-code" key={index}>
            {part.slice(1, -1)}
          </code>
        );
      }

      if (part.trimStart().startsWith("₹")) {
        return (
          <strong className="reply-value" key={index}>
            {part}
          </strong>
        );
      }

      return part;
    });
}

function formatReply(content: string) {
  const lines = content.trim().split(/\r?\n/);
  const headingIndex = lines.findIndex((line) =>
    /^Cheapest fares from .+ on .+:$/i.test(line.trim())
  );

  if (headingIndex >= 0) {
    const heading = lines[headingIndex]
      .trim()
      .match(/^Cheapest fares from (.+?) on (.+):$/i);
    const fareEntries = lines
      .map((line, index) => ({
        fare: /^\s*[-*]\s+/.test(line) ? parseFareEntry(line) : undefined,
        index,
      }))
      .filter(
        (result): result is { fare: FareReplyEntry; index: number } =>
          result.fare !== undefined
      );

    if (heading && fareEntries.length > 0) {
      const overallIndex = lines.findIndex((line) =>
        /^Overall cheapest option:$/i.test(line.trim())
      );
      const overallLine =
        overallIndex >= 0
          ? lines.slice(overallIndex + 1).find((line) => line.trim())
          : undefined;
      const overall = overallLine ? parseFareEntry(overallLine) : undefined;
      const consumed = new Set([
        headingIndex,
        ...fareEntries.map((result) => result.index),
      ]);

      if (overallIndex >= 0) consumed.add(overallIndex);
      if (overall && overallIndex >= 0) {
        consumed.add(lines.indexOf(overallLine ?? "", overallIndex + 1));
      }

      const notes = lines
        .map((line, index) => ({ line: line.trim(), index }))
        .filter((item) => item.line && !consumed.has(item.index));

      return (
        <div className="reply-fare-board">
          <div className="reply-fare-heading">
            <div>
              <span className="reply-fare-kicker">FARE COMPARISON</span>
              <strong className="reply-fare-route">{heading[1]}</strong>
            </div>
            <time className="reply-fare-date">{heading[2]}</time>
          </div>
          <div
            className="reply-fare-list"
            aria-label="Fare options by provider"
          >
            {fareEntries.map(({ fare }, index) =>
              renderFareEntry(fare, `${fare.source}-${fare.flight}-${index}`)
            )}
          </div>
          {overall && (
            <div className="reply-best-fare">
              <div className="reply-best-heading">
                <span>Overall cheapest</span>
                <strong>BEST VALUE</strong>
              </div>
              {renderFareEntry(overall, "overall-cheapest", true)}
            </div>
          )}
          {notes.length > 0 && (
            <div className="reply-fare-notes">
              {notes.map(({ line, index }) => (
                <p
                  className={
                    /warning|stale|incomplete/i.test(line)
                      ? "reply-note warning"
                      : "reply-note"
                  }
                  key={index}
                >
                  {line}
                </p>
              ))}
            </div>
          )}
        </div>
      );
    }
  }

  return content
    .trim()
    .split(/\n\s*\n/)
    .filter(Boolean)
    .flatMap((block, blockIndex) => {
      const lines = block.split(/\r?\n/);
      const markdownHeading =
        lines.length === 1 ? lines[0].match(/^#{1,3}\s+(.+)$/) : null;
      const boldHeading =
        lines.length === 1 ? lines[0].match(/^\*\*(.+?)\*\*:?\s*$/) : null;
      const heading = markdownHeading?.[1] ?? boldHeading?.[1];

      if (heading) {
        return [
          <h4 className="reply-heading" key={blockIndex}>
            {formatInline(heading)}
          </h4>,
        ];
      }

      const segments: {
        kind: "text" | "unordered" | "ordered";
        lines: string[];
      }[] = [];
      let current: (typeof segments)[number] | undefined;

      for (const line of lines) {
        const unordered = line.match(/^\s*[-*]\s+(.+)$/);
        const ordered = line.match(/^\s*\d+[.)]\s+(.+)$/);
        const kind = unordered
          ? "unordered"
          : ordered
            ? "ordered"
            : "text";
        const text = unordered?.[1] ?? ordered?.[1] ?? line;

        if (!current || current.kind !== kind) {
          current = { kind, lines: [] };
          segments.push(current);
        }

        current.lines.push(text);
      }

      return segments.map((segment, segmentIndex) => {
        const key = `${blockIndex}-${segmentIndex}`;

        if (segment.kind === "unordered" || segment.kind === "ordered") {
          const List = segment.kind === "unordered" ? "ul" : "ol";
          return (
            <List className="reply-list" key={key}>
              {segment.lines.map((line, lineIndex) => (
                <li key={lineIndex}>{formatInline(line)}</li>
              ))}
            </List>
          );
        }

        return (
          <p className="reply-paragraph" key={key}>
            {formatInline(segment.lines.join(" "))}
          </p>
        );
      });
    });
}

export default function Chat() {
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, loading]);

  async function send(text = input) {
    const question = text.trim();
    if (!question || loading) return;

    const next: Msg[] = [...messages, { role: "user", content: question }];
    setMessages(next);
    setInput("");
    setError("");
    setLoading(true);

    try {
      const response = await fetch(`${API}/api/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          messages: next
            .slice(-12)
            .map(({ role, content }) => ({ role, content })),
        }),
      });

      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(
          data.detail || `Chat request failed (${response.status})`
        );
      }

      const data: ChatApiResponse = await response.json();
      const answer =
        data.reply ??
        data.answer ??
        data.response ??
        data.content ??
        (typeof data.message === "string"
          ? data.message
          : data.message?.content) ??
        data.choices?.[0]?.message?.content;

      if (typeof answer !== "string") {
        console.error("Unexpected chat response:", data);
        throw new Error("The assistant returned an unexpected response.");
      }

      const suggestions = Array.isArray(data.suggestions)
        ? data.suggestions.filter(
            (suggestion: unknown): suggestion is string =>
              typeof suggestion === "string"
          )
        : [];

      setMessages([
        ...next,
        {
          role: "assistant",
          content: answer,
          suggestions: suggestions.slice(0, 3),
        },
      ]);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Unable to reach the assistant."
      );
    } finally {
      setLoading(false);
    }
  }

  function resetChat() {
    if (loading) return;
    setMessages([]);
    setError("");
    setInput("");
  }

  function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    send();
  }

  return (
    <section className="assistant-panel">
      <div className="assistant-head">
        <div>
          <div className="eyebrow">AEROINDEX INTELLIGENCE</div>
          <h2>Your airfare research assistant</h2>
          <p>
            Ask questions about Indian domestic fares, route prices, and market
            movements.
          </p>
        </div>

        <div className="row" style={{ gap: 8 }}>
          {messages.length > 0 && (
            <button
              type="button"
              className="reset-chat-btn"
              onClick={resetChat}
              disabled={loading}
            >
              New chat
            </button>
          )}
          <span className="assistant-status">
            <span className="status-dot" />
            AI ASSISTANT
          </span>
        </div>
      </div>

      <div className="convo">
        {messages.length === 0 && (
          <div className="assistant-welcome">
            <div className="assistant-mark" aria-hidden="true">✈</div>
            <h3>Ask about routes, dates, or trends</h3>
            <p>
              Answers are grounded in fares and indices observed by Aeroindex.
            </p>
            <div className="assistant-suggestions">
              {SUGGESTIONS.map((suggestion) => (
                <button
                  type="button"
                  className="ask"
                  key={suggestion}
                  onClick={() => send(suggestion)}
                  disabled={loading}
                >
                  {suggestion}
                  <span>↗</span>
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((message, index) => {
          const isFareReply =
            message.role === "assistant" &&
            /^Cheapest fares from .+ on .+:/im.test(message.content);

          return (
            <div
              className={`msg ${message.role} ${
                isFareReply ? "fare-message" : ""
              }`}
              key={index}
            >
              <div className="avatar" aria-hidden="true">
                {message.role === "user" ? "YOU" : "✈"}
              </div>
              <div className="msg-body">
                <div className="msg-heading">
                  <span className="msg-label">
                    {message.role === "user" ? "YOU" : "AEROINDEX AI"}
                  </span>
                </div>
                <div className="msg-content">
                  {message.role === "assistant" ? (
                    formatReply(message.content)
                  ) : (
                    <p>{message.content}</p>
                  )}
                </div>
                {message.role === "assistant" &&
                  message.suggestions &&
                  message.suggestions.length > 0 && (
                    <div
                      className="msg-followups"
                      aria-label="Suggested follow-up questions"
                    >
                      {message.suggestions.map((suggestion) => (
                        <button
                          type="button"
                          className="followup"
                          key={suggestion}
                          onClick={() => send(suggestion)}
                          disabled={loading}
                        >
                          {suggestion}
                          <span aria-hidden="true">→</span>
                        </button>
                      ))}
                    </div>
                  )}
              </div>
            </div>
          );
        })}

        {loading && (
          <div className="msg assistant">
            <div className="avatar" aria-hidden="true">✈</div>
            <div className="msg-body">
              <div className="msg-heading">
                <span className="msg-label">AEROINDEX AI</span>
                <span className="msg-type">WORKING</span>
              </div>
              <p className="typing">Analysing airfare data...</p>
            </div>
          </div>
        )}

        {error && <div className="chat-error">{error}</div>}
        <div ref={bottomRef} />
      </div>

      <form className="composer" onSubmit={handleSubmit}>
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask about a route, a date, or fare trends..."
          disabled={loading}
        />
        <button type="submit" disabled={loading || !input.trim()}>
          {loading ? "..." : "SEND ↗"}
        </button>
      </form>

      <div className="assistant-foot">
        Responses are based on available Aeroindex data. Always verify fares
        with the booking provider.
      </div>
    </section>
  );
}
