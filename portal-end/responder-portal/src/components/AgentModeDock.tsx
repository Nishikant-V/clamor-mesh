interface Props {
  active: boolean
  thought: string
  onToggle: () => void
}

export default function AgentModeDock({ active, thought, onToggle }: Props) {
  return (
    <aside className={`agent-dock ${active ? 'active' : ''}`} aria-label="Dispatch Agent controls">
      {active && (
        <p className="agent-thought" role="status" title={thought || 'Looking at open reports.'}>
          {thought || 'Looking at open reports.'}
        </p>
      )}
      <button
        type="button"
        className={`agent-dock-toggle ${active ? 'active' : ''}`}
        onClick={onToggle}
        aria-pressed={active}
        aria-label={active ? 'Turn Dispatch Agent off' : 'Turn Dispatch Agent on'}
        title={active ? 'Dispatch Agent is active — click to return to manual control' : 'Let Dispatch Agent triage and work the board'}
      >
        <span className="agent-orbit" aria-hidden>
          <span />
        </span>
        <span className="agent-dock-label">
          <strong>Dispatch Agent</strong>
          <small>{active ? 'ON · working the board' : 'OFF · manual control'}</small>
        </span>
      </button>
    </aside>
  )
}
