import { useEffect, useMemo, useState } from 'react'
import type { Incident } from '../types/incident'
import type { ConversationSummary } from '../types/message'
import { displayName } from '../utils/groupIncidents'
import { parseServerTime } from '../utils/serverTime'
import ChatThread from '../components/ChatThread'

interface Props {
  incidents: Incident[]
  conversations: ConversationSummary[]
  loading: boolean
  error: string | null
  unreadByUser: Map<number, number>
  selectedUserId: number | null
  onSelectUser: (userId: number) => void
  onClearSelection: () => void
  composeText?: string | null
}

interface NodeGroup {
  nodeId: string
  label: string
  conversations: ConversationSummary[]
  latestAt: number
}

function nodeLabel(nodeId: string): string {
  return nodeId === 'unassigned' ? 'Unassigned' : `Node ${nodeId}`
}

function matchesQuery(
  conversation: ConversationSummary,
  nodeId: string,
  query: string,
): boolean {
  const q = query.trim().toLowerCase()
  if (!q) return true

  const name = displayName(conversation.userId, conversation.userName).toLowerCase()
  const id = String(conversation.userId)
  const label = nodeLabel(nodeId).toLowerCase()
  const rawNode = nodeId.toLowerCase()
  const snippet = (conversation.lastMessage?.text ?? '').toLowerCase()

  return (
    name.includes(q) ||
    id.includes(q) ||
    label.includes(q) ||
    rawNode.includes(q) ||
    `node ${rawNode}`.includes(q) ||
    `access point ${rawNode}`.includes(q) ||
    snippet.includes(q)
  )
}

function initials(name: string, userId: number): string {
  const words = name
    .replace(/^user\s+/i, '')
    .trim()
    .split(/\s+/)
    .filter(Boolean)
  if (words.length === 0) return String(userId).slice(-2)
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase()
  return `${words[0][0]}${words[words.length - 1][0]}`.toUpperCase()
}

function summarySnippet(conversation: ConversationSummary): string {
  const last = conversation.lastMessage
  if (!last) return 'No messages yet'
  if (last.audio && last.audio.size_bytes > 0) {
    return last.direction === 'downlink' ? 'You sent a voice message' : 'Voice message received'
  }
  const text = last.text?.trim() ?? ''
  if (last.direction === 'downlink' && text) return `You: ${text}`
  return text || 'No message text'
}

export default function MessagesView({
  incidents,
  conversations,
  loading,
  error,
  unreadByUser,
  selectedUserId,
  onSelectUser,
  onClearSelection,
  composeText = null,
}: Props) {
  const seeds = useMemo(() => {
    const map = new Map<number, { userName?: string; node: string }>()
    for (const incident of incidents) {
      const existing = map.get(incident.userId)
      if (!existing) {
        map.set(incident.userId, { userName: incident.userName, node: incident.node })
      } else if (!existing.userName && incident.userName) {
        existing.userName = incident.userName
      }
    }
    return [...map.entries()].map(([userId, meta]) => ({
      userId,
      userName: meta.userName,
      node: meta.node,
    }))
  }, [incidents])

  const nodeByUser = useMemo(() => {
    const map = new Map<number, string>()
    for (const seed of seeds) map.set(seed.userId, seed.node)
    return map
  }, [seeds])

  const [query, setQuery] = useState('')
  const [collapsedNodes, setCollapsedNodes] = useState<Set<string>>(() => new Set())

  useEffect(() => {
    if (!query.trim()) return
    setCollapsedNodes(new Set())
  }, [query])

  useEffect(() => {
    if (selectedUserId == null) return
    const nodeId = nodeByUser.get(selectedUserId)
    if (!nodeId) return
    setCollapsedNodes(current => {
      if (!current.has(nodeId)) return current
      const next = new Set(current)
      next.delete(nodeId)
      return next
    })
  }, [selectedUserId, nodeByUser])

  const filtered = conversations.filter(conversation => {
    const nodeId = nodeByUser.get(conversation.userId) ?? 'unassigned'
    return matchesQuery(conversation, nodeId, query)
  })

  const nodeGroups = useMemo(() => {
    const groups = new Map<string, NodeGroup>()
    for (const conversation of filtered) {
      const nodeId = nodeByUser.get(conversation.userId) ?? 'unassigned'
      const existing = groups.get(nodeId)
      const latestAt = conversation.lastMessage
        ? parseServerTime(conversation.lastMessage.created_at) ?? 0
        : 0
      if (existing) {
        existing.conversations.push(conversation)
        existing.latestAt = Math.max(existing.latestAt, latestAt)
      } else {
        groups.set(nodeId, {
          nodeId,
          label: nodeLabel(nodeId),
          conversations: [conversation],
          latestAt,
        })
      }
    }
    return [...groups.values()]
      .map(group => ({
        ...group,
        conversations: [...group.conversations].sort((a, b) => {
          const aTime = a.lastMessage ? parseServerTime(a.lastMessage.created_at) ?? 0 : 0
          const bTime = b.lastMessage ? parseServerTime(b.lastMessage.created_at) ?? 0 : 0
          return bTime - aTime || a.userId - b.userId
        }),
      }))
      .sort((a, b) => b.latestAt - a.latestAt || a.label.localeCompare(b.label))
  }, [filtered, nodeByUser])

  const active =
    conversations.find(c => c.userId === selectedUserId) ??
    (selectedUserId != null
      ? {
          userId: selectedUserId,
          userName: seeds.find(s => s.userId === selectedUserId)?.userName,
          messageCount: 0,
        }
      : null)

  const activeName = active ? displayName(active.userId, active.userName) : ''
  const activeNode = active ? nodeByUser.get(active.userId) : undefined
  const activeUnread = active ? unreadByUser.get(active.userId) ?? 0 : 0

  function toggleGroup(nodeId: string) {
    setCollapsedNodes(current => {
      const next = new Set(current)
      if (next.has(nodeId)) next.delete(nodeId)
      else next.add(nodeId)
      return next
    })
  }

  function conversationUnreadCount(conversation: ConversationSummary): number {
    return unreadByUser.get(conversation.userId) ?? 0
  }

  return (
    <section
      className={`messages-view ${active ? 'has-active' : ''}`}
      aria-label="Messages"
    >
      <aside className="messages-inbox" aria-label="Conversations">
        <div className="messages-inbox-header">
          <div className="messages-inbox-title">
            <h2>Conversations</h2>
            <span className="messages-count" aria-label={`${conversations.length} conversations`}>
              {conversations.length}
            </span>
          </div>
          <div className="messages-search">
            <SearchIcon />
            <input
              type="search"
              value={query}
              onChange={event => setQuery(event.target.value)}
              placeholder="Search people, nodes or messages"
              aria-label="Search conversations"
            />
            {query && (
              <button
                type="button"
                className="messages-search-clear"
                aria-label="Clear search"
                title="Clear search"
                onClick={() => setQuery('')}
              >
                ×
              </button>
            )}
          </div>
        </div>
        {loading && conversations.length === 0 && (
          <p className="chat-muted messages-inbox-status">Loading conversations…</p>
        )}
        {error && (
          <p className="chat-error" role="alert">
            {error}
          </p>
        )}
        <div className="conversation-list">
          {nodeGroups.map(group => {
            const expanded = !collapsedNodes.has(group.nodeId)
            const groupUnread = group.conversations.some(conversation => conversationUnreadCount(conversation) > 0)
            return (
              <div key={group.nodeId} className={`node-group ${expanded ? 'open' : ''}`}>
                <button
                  type="button"
                  className="node-group-header"
                  aria-expanded={expanded}
                  aria-label={`${expanded ? 'Collapse' : 'Expand'} ${group.label}${groupUnread ? ', unread messages' : ''}`}
                  onClick={() => toggleGroup(group.nodeId)}
                >
                  <span className="node-group-title">
                    <span className={`node-chevron ${expanded ? 'open' : ''}`} aria-hidden>
                      <ChevronIcon />
                    </span>
                    <strong>{group.label}</strong>
                    {groupUnread && <span className="unread-dot" aria-hidden />}
                  </span>
                  <span className="small-label">
                    {group.conversations.length}{' '}
                    {group.conversations.length === 1 ? 'person' : 'people'}
                  </span>
                </button>
                {expanded && (
                  <div className="node-group-people">
                    {group.conversations.map(conversation => {
                      const name = displayName(conversation.userId, conversation.userName)
                      const snippet = summarySnippet(conversation)
                      const when = conversation.lastMessage
                        ? relativeTime(conversation.lastMessage.created_at)
                        : ''
                      const unreadCount = conversationUnreadCount(conversation)
                      const unread = unreadCount > 0
                      const isSelected = selectedUserId === conversation.userId
                      const hasVoice = Boolean(
                        conversation.lastMessage?.audio &&
                          conversation.lastMessage.audio.size_bytes > 0,
                      )
                      return (
                        <button
                          key={conversation.userId}
                          type="button"
                          className={`conversation-row ${isSelected ? 'selected' : ''} ${unread ? 'unread' : ''}`}
                          data-conversation-user={conversation.userId}
                          aria-current={isSelected ? 'true' : undefined}
                          aria-label={`${name}, user ${conversation.userId}${unread ? `, ${unreadCount} unread` : ''}${when ? `, ${when}` : ''}`}
                          onClick={() => onSelectUser(conversation.userId)}
                        >
                          <span className="conversation-avatar" aria-hidden>
                            {initials(name, conversation.userId)}
                          </span>
                          <span className="conversation-copy">
                            <span className="conversation-top">
                              <span className="conversation-name">
                                {unread ? (
                                  <span className="unread-dot" aria-hidden />
                                ) : (
                                  <span className="unread-dot-spacer" aria-hidden />
                                )}
                                <strong>{name}</strong>
                              </span>
                              <span className="conversation-time small-label">{when}</span>
                            </span>
                            <span className="conversation-bottom">
                              <span className={`conversation-snippet ${hasVoice ? 'voice' : ''}`}>
                                {hasVoice && <VoiceGlyph />}
                                {snippet}
                              </span>
                              {unread && (
                                <span className="conversation-unread-count" aria-hidden>
                                  {unreadCount > 99 ? '99+' : unreadCount}
                                </span>
                              )}
                            </span>
                          </span>
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
          {!loading && nodeGroups.length === 0 && (
            <div className="messages-inbox-empty">
              <p className="chat-muted">
                {query.trim()
                  ? 'No nodes or users match that search.'
                  : 'No connected users yet.'}
              </p>
              {query.trim() && (
                <button type="button" className="text-btn" onClick={() => setQuery('')}>
                  Clear search
                </button>
              )}
            </div>
          )}
        </div>
      </aside>
      <div className="messages-thread">
        {active ? (
          <>
            <div className="messages-thread-header">
              <button
                type="button"
                className="messages-back-btn"
                onClick={onClearSelection}
                aria-label="Back to conversations"
                title="Back to conversations"
              >
                <BackIcon />
              </button>
              <span className="conversation-avatar thread-avatar" aria-hidden>
                {initials(activeName, active.userId)}
              </span>
              <div className="messages-thread-title">
                <strong>{activeName}</strong>
                <span className="small-label">
                  ID {active.userId}
                  {activeNode
                    ? ` · ${nodeLabel(activeNode)}`
                    : ''}
                  {activeUnread > 0 ? ` · ${activeUnread} unread` : ''}
                </span>
              </div>
            </div>
            <ChatThread userId={active.userId} active composeText={composeText} />
          </>
        ) : (
          <div className="messages-empty">
            <span className="messages-empty-icon" aria-hidden>
              <MessageIcon />
            </span>
            <p>Select a person on a connected node to message them.</p>
            <span className="small-label">
              Text and voice messages arrive here from the mesh.
            </span>
          </div>
        )}
      </div>
    </section>
  )
}

function ChevronIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden>
      <path d="M4.25 2.5 7.75 6l-3.5 3.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function SearchIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden>
      <circle cx="7" cy="7" r="4.4" stroke="currentColor" strokeWidth="1.5" />
      <path d="m10.4 10.4 3.1 3.1" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  )
}

function BackIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden>
      <path d="M9.8 3.2 5 8l4.8 4.8" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function VoiceGlyph() {
  return (
    <svg width="12" height="12" viewBox="0 0 14 14" fill="none" aria-hidden>
      <rect x="4.7" y="1.6" width="4.6" height="6.8" rx="2.3" stroke="currentColor" strokeWidth="1.3" />
      <path d="M2.8 6.5a4.2 4.2 0 0 0 8.4 0M7 10.8v2M4.9 12.8h4.2" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
    </svg>
  )
}

function MessageIcon() {
  return (
    <svg width="26" height="26" viewBox="0 0 28 28" fill="none" aria-hidden>
      <path
        d="M4 6.5h20a1.5 1.5 0 0 1 1.5 1.5v10a1.5 1.5 0 0 1-1.5 1.5H10l-5 4v-4H4A1.5 1.5 0 0 1 2.5 18V8A1.5 1.5 0 0 1 4 6.5Z"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinejoin="round"
      />
      <path d="M8 11.5h12M8 15h8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  )
}

function relativeTime(iso: string): string {
  const then = parseServerTime(iso)
  if (then == null) return ''
  const ms = Date.now() - then
  if (ms < 0) return 'now'
  const minutes = Math.round(ms / 60000)
  if (minutes < 1) return 'now'
  if (minutes < 60) return `${minutes}m`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${hours}h`
  const days = Math.round(hours / 24)
  if (days < 7) return `${days}d`
  return new Date(then).toLocaleDateString([], { month: 'short', day: 'numeric' })
}
