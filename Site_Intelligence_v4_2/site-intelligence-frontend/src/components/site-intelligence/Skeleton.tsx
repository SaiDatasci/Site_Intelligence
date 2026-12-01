/** Loading placeholders. Shown while a ranking run is in flight so the layout never jumps. */
export function GridSkeleton({ rows = 8 }: { rows?: number }) {
  return (
    <div className="si-skeleton-grid" aria-hidden="true">
      {Array.from({ length: rows }, (_, i) => (
        <div className="si-skeleton-row" key={i}>
          <span className="si-sk si-sk-rank" />
          <span className="si-sk si-sk-name" />
          <span className="si-sk si-sk-badge" />
          <span className="si-sk si-sk-badge" />
          <span className="si-sk si-sk-num" />
          <span className="si-sk si-sk-num" />
        </div>
      ))}
    </div>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="si-emptystate">
      <div className="si-emptystate-mark" aria-hidden="true" />
      <p className="si-emptystate-title">{title}</p>
      {hint && <p className="si-muted">{hint}</p>}
    </div>
  );
}
