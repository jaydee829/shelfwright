import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  getCurrentConversation,
  newConversation,
  streamChat,
  type AnsweredBy,
  type ChatMessage,
  type ChatRec,
  type ResumableConversation,
} from '../api/client'
import { labelForActivity, type ActivityStep } from '../api/activityLabels'
import ChatBookRows from '../components/ChatBookRows'
import ChatOffer from '../components/ChatOffer'
import ReplyModelLabel from '../components/ReplyModelLabel'
import { chatOfferWords } from '../lib/chatOffer'
import { lastActiveLabel } from '../lib/lastActive'
import { CompletedActivityTrail, LiveActivityTrail } from './ActivityTrail'
import './ChatView.css'

// A turn Claude could not start (#190, ADR-148): the message it was for, the failure's kind, and what
// the reader is told. `id` changes with each stop, so a second failure is announced again.
interface Offer {
  id: number
  message: string
  kind: string
  sentence: string
  /** Set when the turn was on the reader's own Claude key (#192). */
  keySource?: 'reader'
}

// Minimal, dependency-free inline markdown for assistant replies: **bold**, *italic* / _italic_,
// and line breaks. Builds React elements (never innerHTML), so there is no injection surface.
function renderInline(text: string): ReactNode[] {
  const out: ReactNode[] = []
  // `_italic_` only at word boundaries, so snake_case (e.g. search_internal_database) isn't italicised.
  const re = /(\*\*[^*\n]+\*\*|\*[^*\n]+\*|(?<![A-Za-z0-9])_[^_\n]+_(?![A-Za-z0-9]))/g
  let last = 0
  let k = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index))
    const tok = m[0]
    if (tok.startsWith('**')) out.push(<strong key={k++}>{tok.slice(2, -2)}</strong>)
    else out.push(<em key={k++}>{tok.slice(1, -1)}</em>)
    last = m.index + tok.length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

function FormattedText({ text }: { text: string }) {
  return (
    <>
      {text.split('\n').map((line, i) => (
        <span key={i}>
          {i > 0 && <br />}
          {renderInline(line)}
        </span>
      ))}
    </>
  )
}

export default function ChatView() {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  // The conversation on screen, sent with each message so the turn continues it (#264); null on a
  // blank chat. `resumable` is the dormant conversation the blank chat offers to continue.
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [resumable, setResumable] = useState<ResumableConversation | null>(null)
  const [input, setInput] = useState('')
  const [liveSteps, setLiveSteps] = useState<ActivityStep[]>([])
  const [offer, setOffer] = useState<Offer | null>(null)
  const [sending, setSending] = useState(false)
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'failed'>('loading')
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [startingNew, setStartingNew] = useState(false)
  const [newChatFailed, setNewChatFailed] = useState(false)
  const bottomRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const stepId = useRef(0)
  const offerId = useRef(0)
  const offerRetryRef = useRef<HTMLElement | null>(null)
  // Set the moment a turn starts, before React re-renders with `sending`: two presses in the same
  // tick both see the old `canSend`, and only this stops the second from sending the message again.
  const turnLock = useRef(false)
  // After a press on the offer, where focus goes once that turn ends (the pressed button is gone).
  const focusAfterOffer = useRef(false)

  // The thread has exactly one writer at a time (#105): the initial load, a send, or "New chat".
  // Each of them replaces or rewrites the tail of `messages`, so letting two overlap loses a turn —
  // a late history response used to overwrite the optimistic [user, placeholder] pair, after which
  // the stream grafted the reply over the last *server* message. Merging the late history under the
  // optimistic turn instead cannot be made safe: messages carry no ids, and a history read that
  // lands after the server stored the new turn already contains it, so the turn would show twice.
  //
  // A failed load keeps Send held: the thread on screen is not the stored one, and a retry that
  // answered after a send would be the same overwrite again. The ways out are "Try again" and
  // "New chat", which replaces the thread with one the server has just created.
  const busy = loadState === 'loading' || sending || startingNew
  const canSend = loadState === 'ready' && !busy

  useEffect(() => {
    let live = true
    getCurrentConversation()
      .then((c) => {
        if (!live) return
        setMessages(c.messages)
        setConversationId(c.id)
        setResumable(c.resumable ?? null)
        setLoadState('ready')
      })
      .catch(() => {
        if (live) setLoadState('failed')
      })
    return () => {
      live = false
    }
  }, [loadAttempt])

  function retryLoad() {
    if (loadState !== 'failed' || busy) return
    setLoadState('loading')
    setLoadAttempt((n) => n + 1)
  }

  // Continue needs no request: the offer carried the messages. Nothing is stored until the reader
  // sends, so a reload before then shows the blank chat and the offer again.
  function continueEarlier() {
    if (!resumable || busy) return
    setMessages(resumable.messages)
    setConversationId(resumable.id)
    setResumable(null)
    // The control unmounts on click; keep keyboard and screen-reader focus in the conversation.
    inputRef.current?.focus()
  }

  useEffect(() => {
    bottomRef.current?.scrollIntoView?.({ behavior: 'smooth' })
  }, [messages, liveSteps, offer])

  useEffect(() => {
    if (!focusAfterOffer.current || sending) return
    focusAfterOffer.current = false
    // Back where the reader was: on the offer again if the turn stopped again, else the message box.
    if (offer) offerRetryRef.current?.focus()
    else inputRef.current?.focus()
  }, [offer, sending])

  function send() {
    const text = input.trim()
    if (!text) return
    void runTurn(text, {})
  }

  /** The offer's buttons: the same message again, on the normal route or on the standard model. */
  function answerAgain(standard: boolean) {
    if (!offer) return
    void runTurn(offer.message, { again: true, ...(standard && { standardReason: offer.kind }) })
  }

  async function runTurn(text: string, { again = false, standardReason }: { again?: boolean; standardReason?: string }) {
    if (turnLock.current || !canSend) return
    turnLock.current = true
    setNewChatFailed(false)
    setSending(true)
    const showing = conversationId
    setLiveSteps([])
    stepId.current = 0
    let steps: ActivityStep[] = []
    let lastDetail = ''
    // Append the user turn plus an in-flight assistant placeholder (empty content; not rendered
    // as a bubble until text arrives — the live trail is the pending indicator). Pressing the
    // offer sends the message that is already on screen, so only the placeholder is added.
    if (again) {
      focusAfterOffer.current = true
      setMessages((m) => [...m, { role: 'assistant', content: '' }])
    } else {
      setInput('')
      // A new message instead of either button: the stopped turn keeps its sentence, as any failed
      // turn does, and the offer is gone.
      const stopped: ChatMessage[] = offer ? [{ role: 'assistant', content: offer.sentence }] : []
      setOffer(null)
      setMessages((m) => [...m, ...stopped, { role: 'user', content: text }, { role: 'assistant', content: '' }])
    }
    // Claude stopped before any tool and the reader may choose the standard model (ADR-148).
    let stoppedWith: { kind: string; sentence: string; keySource?: 'reader' } | undefined
    let reply = ''
    // The books this reply presented (#163). They arrive after the text, and every later
    // rewrite of the in-flight message must carry them, or the rows would vanish.
    let books: ChatRec[] | undefined
    // Who answered (#190) arrives after the text; like the books, every later rewrite carries it.
    let answeredBy: AnsweredBy | undefined
    const inFlight = (): ChatMessage => ({
      role: 'assistant',
      content: reply,
      ...(books && { recommendations: books }),
      ...(answeredBy && { answered_by: answeredBy }),
    })
    const fail = (detail: string) => {
      reply = reply || detail
      setMessages((m) => [...m.slice(0, -1), inFlight()])
    }
    const turn = streamChat(text, {
      conversationId: showing,
      onConversation: ({ id, startedNew, moved, messages: thread }) => {
        setConversationId(id)
        // Withdrawn only now: a send the server refused before planning (the daily limit, the
        // length limit) or a network failure created nothing, and the offer still stands.
        setResumable(null)
        if (moved) {
          // The reader's newest conversation took the turn (another device or tab wrote there):
          // show that thread under this exchange.
          setMessages((m) => [...(thread ?? []), ...m.slice(-2)])
        } else if (startedNew && showing !== null) {
          // The thread on screen could not take the message (it expired, or a newer conversation
          // went quiet too): show the new thread, which holds only this turn.
          setMessages((m) => m.slice(-2))
        }
      },
      onActivity: (kind, detail) => {
        const label = labelForActivity(kind, detail)
        if (!label) return
        // Dedupe on the stable detail key, NOT the phrase: labelForActivity picks a random
        // phrase each call, so consecutive same-stage events would otherwise read as distinct.
        const normalizedDetail = (detail || '').toLowerCase()
        if (normalizedDetail === lastDetail) return
        lastDetail = normalizedDetail
        const prev = steps[steps.length - 1]
        if (prev && prev.status === 'running') {
          steps = [
            ...steps.slice(0, -1),
            { ...prev, status: 'done' },
            { id: ++stepId.current, text: label.text, stepKind: label.stepKind, status: 'running' },
          ]
        } else {
          steps = [...steps, { id: ++stepId.current, text: label.text, stepKind: label.stepKind, status: 'running' }]
        }
        setLiveSteps(steps)
      },
      onText: (chunk) => {
        reply += chunk
        setOffer(null)
        setMessages((m) => [...m.slice(0, -1), inFlight()])
      },
      onRecommendations: (items) => {
        books = items
        setMessages((m) => [...m.slice(0, -1), inFlight()])
      },
      onAnsweredBy: (who) => {
        answeredBy = who
        setMessages((m) => [...m.slice(0, -1), inFlight()])
      },
      onError: (detail, offered) => {
        // `!reply`: the server sends no text before an offer today; were it to stream text one day, a turn
        // that had begun to answer must end as a failed reply, not vanish under the offer.
        if (offered && !reply) stoppedWith = { kind: offered.kind, sentence: detail, ...(offered.keySource && { keySource: offered.keySource }) }
        else fail(detail)
      },
      ...(standardReason && { standardModel: { reason: standardReason } }),
    })
    // streamChat reports its failures through onError, but `sending` holds Send and New chat, so a
    // rejection it did not expect must still end the turn rather than lock the view until reload.
    await turn.catch(() => fail('The Librarian hit a problem. Please try again.'))
    if (stoppedWith) {
      // Nothing was stored for this turn: the reader's message stays, with the offer under it.
      const stopped = stoppedWith
      setMessages((m) => m.slice(0, -1))
      setOffer({ id: ++offerId.current, message: text, ...stopped })
    } else {
      setOffer(null)
      // Finalize: mark the last running step done and attach the trail to the assistant message.
      steps = steps.map((s) => (s.status === 'running' ? { ...s, status: 'done' } : s))
      setMessages((m) => {
        const copy = [...m]
        const last = copy[copy.length - 1]
        if (last && last.role === 'assistant') copy[copy.length - 1] = { ...last, steps }
        return copy
      })
    }
    setLiveSteps([])
    setSending(false)
    turnLock.current = false
  }

  async function startNew() {
    if (busy) return
    setStartingNew(true)
    setNewChatFailed(false)
    try {
      const c = await newConversation()
      setMessages(c.messages)
      setConversationId(c.id)
      setResumable(null)
      setOffer(null)
      setLiveSteps([])
      // Also the way out of a failed load: the thread is now the one the server just created.
      setLoadState('ready')
    } catch {
      setNewChatFailed(true)
    } finally {
      setStartingNew(false)
    }
  }

  return (
    <div className="chat">
      <div className="chat-thread">
        {loadState === 'loading' && <p className="chat-loading" role="status">Loading your conversation…</p>}
        {loadState === 'failed' && (
          <div className="chat-error" role="alert">
            <p>Couldn't load your conversation. Try again, or start a new chat.</p>
            <button className="btn btn--ghost" onClick={retryLoad} disabled={busy}>Try again</button>
          </div>
        )}
        {loadState === 'ready' && resumable && (
          <p className="chat-resume">
            <button className="link-btn link-btn--accent" type="button" onClick={continueEarlier} disabled={busy}>
              Continue your earlier chat
            </button>
            <span className="chat-resume__when">{lastActiveLabel(resumable.last_active_at)}</span>
          </p>
        )}
        {messages.map((m, i) => (
          <div key={i} className="msg-row">
            {m.role === 'assistant' && m.steps && m.steps.length > 0 && <CompletedActivityTrail steps={m.steps} />}
            {(m.content || m.role === 'user') && (
              <div className={`bubble ${m.role}`}>
                {m.role === 'assistant' ? <FormattedText text={m.content} /> : m.content}
              </div>
            )}
            {m.role === 'assistant' && m.content && m.answered_by && <ReplyModelLabel answeredBy={m.answered_by} />}
            {m.role === 'assistant' && m.recommendations && m.recommendations.length > 0 && (
              <ChatBookRows items={m.recommendations} />
            )}
          </div>
        ))}
        {offer && (
          <ChatOffer
            key={offer.id}
            words={{ ...chatOfferWords(offer.kind, offer.keySource), sentence: offer.sentence }}
            disabled={busy}
            onRetry={() => answerAgain(false)}
            onStandard={() => answerAgain(true)}
            firstRef={offerRetryRef}
          />
        )}
        {sending && <LiveActivityTrail steps={liveSteps} />}
        <div ref={bottomRef} />
      </div>
      <form
        className="chat-input"
        onSubmit={(e) => {
          e.preventDefault()
          send()
        }}
      >
        {newChatFailed && (
          <p className="chat-error chat-error--inline" role="alert">Couldn't start a new chat. Please try again.</p>
        )}
        <button className="btn btn--ghost" type="button" onClick={() => void startNew()} disabled={busy}>New chat</button>
        <input
          ref={inputRef}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask the Librarian…"
          aria-label="Message"
        />
        <button className="btn" type="submit" disabled={!canSend}>Send</button>
      </form>
    </div>
  )
}
