import React from "react";
import ReactMarkdown from "react-markdown";
import type { ChatMessage } from "../../types/domain";
import { Spinner } from "../../components/ui/Spinner";
import { useResponseSelection } from "../../contexts/ResponseSelectionContext";
import ReasoningSection from "../../components/ui/ReasoningSection";
import { ZoteroLink } from "../../components/ui/ZoteroLink";
import type { Source } from "../../types/session";
import { normaliseMarkdown } from "./markdown";
import { answerNote, splitCitationMarks } from "./sources";

interface Props {
  messages: ChatMessage[];
  loading: boolean;
  onSend: (content: string) => void;
}

function formatMessageWithCitations(content: string | undefined, sources?: Source[]): React.ReactNode {
  // Handle undefined or empty content
  if (!content) {
    return <span>No response available</span>;
  }
  
  const processedContent = normaliseMarkdown(content);
  
  // Custom renderer that handles citations inline without breaking flow
  const renderContentWithCitations = (text: string) =>
    splitCitationMarks(text, sources).map((part, i) =>
      typeof part === "string" ? (
        part
      ) : (
        <sup key={i} className="citation-ref">
          <ZoteroLink itemKey={part.source?.itemKey} groupId={part.source?.groupId}>{part.mark}</ZoteroLink>
        </sup>
      )
    );

  return (
    <ReactMarkdown
      components={{
        // Paragraph handling - render inline content properly
        p: ({node, children, ...props}) => {
          // Process children to handle citations
          const processedChildren = React.Children.map(children, (child) => {
            if (typeof child === 'string') {
              return renderContentWithCitations(child);
            }
            return child;
          });
          return <p {...props}>{processedChildren}</p>;
        },
        // Headings with proper spacing
        h1: ({node, children, ...props}) => {
          const processedChildren = React.Children.map(children, (child) => {
            if (typeof child === 'string') {
              return renderContentWithCitations(child);
            }
            return child;
          });
          return <h1 {...props}>{processedChildren}</h1>;
        },
        h2: ({node, children, ...props}) => {
          const processedChildren = React.Children.map(children, (child) => {
            if (typeof child === 'string') {
              return renderContentWithCitations(child);
            }
            return child;
          });
          return <h2 {...props}>{processedChildren}</h2>;
        },
        h3: ({node, children, ...props}) => {
          const processedChildren = React.Children.map(children, (child) => {
            if (typeof child === 'string') {
              return renderContentWithCitations(child);
            }
            return child;
          });
          return <h3 {...props}>{processedChildren}</h3>;
        },
        // Strong (bold) with citation support
        strong: ({node, children, ...props}) => {
          const processedChildren = React.Children.map(children, (child) => {
            if (typeof child === 'string') {
              return renderContentWithCitations(child);
            }
            return child;
          });
          return <strong {...props}>{processedChildren}</strong>;
        },
        em: ({node, children, ...props}) => {
          const processedChildren = React.Children.map(children, (child) => {
            if (typeof child === 'string') {
              return renderContentWithCitations(child);
            }
            return child;
          });
          return <em {...props}>{processedChildren}</em>;
        },
        code: ({node, ...props}) => <code {...props} />,
        pre: ({node, ...props}) => <pre {...props} />,
        ul: ({node, ...props}) => <ul {...props} />,
        ol: ({node, ...props}) => <ol {...props} />,
        li: ({node, children, ...props}) => {
          const processedChildren = React.Children.map(children, (child) => {
            if (typeof child === 'string') {
              return renderContentWithCitations(child);
            }
            return child;
          });
          return <li {...props}>{processedChildren}</li>;
        },
        blockquote: ({node, ...props}) => <blockquote {...props} />,
        a: ({node, ...props}) => <a target="_blank" rel="noopener noreferrer" {...props} />,
      }}
    >
      {processedContent}
    </ReactMarkdown>
  );
}

const ChatMessages: React.FC<Props> = ({ messages, loading, onSend }) => {
  const messagesEndRef = React.useRef<HTMLDivElement>(null);
  const [copiedId, setCopiedId] = React.useState<string | null>(null);
  const { selectedResponseId, setSelectedResponseId } = useResponseSelection();

  React.useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, loading]);

  const handleCopy = async (content: string, messageId: string) => {
    try {
      await navigator.clipboard.writeText(content);
      setCopiedId(messageId);
      setTimeout(() => setCopiedId(null), 2000);
    } catch (err) {
      console.error("Failed to copy:", err);
    }
  };

  return (
    <div className="chat-view__messages">
      <div className="message-list">
        {messages.length === 0 && !loading && (
          <div className="message-list__empty">
            <div className="desk-intro">
              <h2>Ask your library.</h2>
              <p>
                A model answers from passages in your library, citing each one by number. Check every claim against the
                evidence beside it: the answer is the model's reading, not your sources'.
              </p>
              <p>
                Start here to find your way into a topic, or start in search, where results come back ranked with no model
                in between, and add items to the context folder below to answer from those alone.
              </p>
            </div>
          </div>
        )}
        {messages.map((m) => {
          const isAnswer = m.role === "assistant";
          const selected = isAnswer && selectedResponseId === m.id;
          return (
            <article
              key={m.id}
              className={["message", isAnswer ? "message--assistant" : "message--user", selected ? "message--selected" : ""].filter(Boolean).join(" ")}
              data-response-id={isAnswer ? m.id : undefined}
              onClick={isAnswer ? () => setSelectedResponseId(m.id) : undefined}
            >
              <div className="message__role">
                {isAnswer ? (
                  <>
                    <span>Answer</span>
                    <span className="message__note"> · {answerNote(m)}</span>
                  </>
                ) : (
                  "Your question"
                )}
              </div>
              <div className="message__body">{formatMessageWithCitations(m.content, m.sources)}</div>
              {isAnswer && m.reasoning && <ReasoningSection reasoning={m.reasoning} messageId={m.id} />}
              {isAnswer && (
                <div className="message__actions">
                  <button
                    type="button"
                    className="btn"
                    onClick={(e) => {
                      e.stopPropagation();
                      handleCopy(m.content, m.id);
                    }}
                  >
                    {copiedId === m.id ? "Copied" : "Copy answer"}
                  </button>
                  {!loading && m === messages[messages.length - 1] && (
                    <button
                      type="button"
                      className="btn"
                      title="Search the rest of your library on the same topic, leaving out the papers already used"
                      onClick={(e) => {
                        e.stopPropagation();
                        onSend("Search my library more widely on this topic"); // the backend reads this wording
                      }}
                    >
                      Search wider
                    </button>
                  )}
                  {!selected && (
                    <button type="button" className="btn" onClick={() => setSelectedResponseId(m.id)}>
                      Show its evidence
                    </button>
                  )}
                </div>
              )}
            </article>
          );
        })}
        {loading && (
          <article className="message message--assistant" aria-busy="true">
            <div className="message__role">Answer</div>
            <div className="message__body message__body--working">
              <Spinner size="sm" />
              <span>Reading your library and writing an answer…</span>
            </div>
          </article>
        )}
        <div ref={messagesEndRef} />
      </div>
    </div>
  );
};

export default ChatMessages;
