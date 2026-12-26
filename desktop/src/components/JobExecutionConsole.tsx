import { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown } from 'lucide-react';
import type { JobEvent, JobStreamConnectionState } from '../types/aether';
import { getEventTag } from '../workflows/jobPreview';

const STREAM_BADGE: Record<
  JobStreamConnectionState,
  { label: string; tone: 'is-indigo' | 'is-amber' | 'is-neutral' }
> = {
  connected: { label: 'LIVE WS', tone: 'is-indigo' },
  reconnecting: { label: 'CONNECTING', tone: 'is-amber' },
  stale: { label: 'Stream Stale · Reconnecting', tone: 'is-amber' },
  closed: { label: 'SYNCED', tone: 'is-neutral' },
};

function formatEventTime(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return '--:--:--';
  return parsed.toLocaleTimeString('en-US', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

interface JobExecutionConsoleProps {
  jobId: string;
  isDistributed: boolean;
  isTerminal: boolean;
  rankNumbers: number[];
  events: JobEvent[];
  streamState: JobStreamConnectionState;
}

export function JobExecutionConsole({
  jobId,
  isDistributed,
  isTerminal,
  rankNumbers,
  events,
  streamState,
}: JobExecutionConsoleProps) {
  const consoleRef = useRef<HTMLDivElement | null>(null);
  const [autoScroll, setAutoScroll] = useState(true);
  const [selectedRank, setSelectedRank] = useState<number | null>(null);
  const [streamHasDropped, setStreamHasDropped] = useState(false);

  useEffect(() => {
    setAutoScroll(true);
    setSelectedRank(null);
    setStreamHasDropped(false);
  }, [jobId]);

  useEffect(() => {
    if (isTerminal || streamState === 'connected' || streamState === 'closed') {
      setStreamHasDropped(false);
    } else if (streamState === 'stale') {
      setStreamHasDropped(true);
    }
  }, [streamState, isTerminal]);

  const visibleEvents = useMemo(() => {
    if (!isDistributed || selectedRank === null) {
      return events;
    }
    return events.filter((ev) => ev.worker_rank === selectedRank);
  }, [events, isDistributed, selectedRank]);

  useEffect(() => {
    const el = consoleRef.current;
    if (!el || !autoScroll) return;
    el.scrollTop = el.scrollHeight;
  }, [visibleEvents, autoScroll]);

  function handleConsoleScroll() {
    const el = consoleRef.current;
    if (!el) return;
    const distanceFromBottom =
      el.scrollHeight - el.scrollTop - el.clientHeight;
    setAutoScroll(distanceFromBottom <= 28);
  }

  function jumpToLatest() {
    const el = consoleRef.current;
    setAutoScroll(true);
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }

  const isStaleStream =
    !isTerminal &&
    (streamState === 'stale' ||
      (streamHasDropped && streamState === 'reconnecting'));
  const streamMeta = isStaleStream
    ? STREAM_BADGE.stale
    : STREAM_BADGE[streamState];

  return (
    <div className="job-console-section">
      <div className="job-section-bar">
        <div className="panel-title-group">
          <h3 className="panel-title">Execution Console</h3>
          <span
            className={`status-badge ${streamMeta.tone}`}
            role={isStaleStream ? 'status' : undefined}
          >
            {streamState === 'connected' ? (
              <span className="pulse-dot is-indigo" aria-hidden="true" />
            ) : null}
            <span>{streamMeta.label}</span>
          </span>
        </div>

        <div className="job-console-controls">
          {isDistributed && rankNumbers.length > 0 ? (
            <div
              className="rank-filter-bar"
              role="group"
              aria-label="Filter console logs by rank"
            >
              <button
                type="button"
                className={`rank-filter-pill mono-data${
                  selectedRank === null ? ' is-active' : ''
                }`}
                aria-pressed={selectedRank === null}
                onClick={() => setSelectedRank(null)}
              >
                All
              </button>
              {rankNumbers.map((rank) => (
                <button
                  key={rank}
                  type="button"
                  className={`rank-filter-pill mono-data${
                    selectedRank === rank ? ' is-active' : ''
                  }`}
                  aria-pressed={selectedRank === rank}
                  onClick={() => setSelectedRank(rank)}
                >
                  Rank {rank}
                </button>
              ))}
            </div>
          ) : null}

          {!autoScroll ? (
            <button
              type="button"
              className="btn-ghost-sm"
              onClick={jumpToLatest}
            >
              <ArrowDown size={12} strokeWidth={2} aria-hidden="true" />
              <span>Follow latest</span>
            </button>
          ) : (
            <span className="cell-secondary mono-data">
              {visibleEvents.length} lines
            </span>
          )}
        </div>
      </div>

      <div
        ref={consoleRef}
        className="job-console-well mono-data"
        onScroll={handleConsoleScroll}
        role="log"
        aria-live="polite"
        aria-label="Job execution console output"
      >
        {visibleEvents.length === 0 ? (
          <div className="job-console-empty">
            {selectedRank !== null
              ? `No log events recorded for Rank ${selectedRank} yet.`
              : 'Waiting for worker events and container stdout/stderr...'}
          </div>
        ) : (
          visibleEvents.map((ev) => {
            const tag = getEventTag(ev.event_type);
            const rankLabel =
              ev.worker_rank !== null && ev.worker_rank !== undefined
                ? `R${ev.worker_rank}`
                : 'SYS';
            return (
              <div
                key={`${ev.event_id}-${ev.seq}`}
                className={`console-line ${tag.tone}${
                  isDistributed ? ' is-distributed' : ''
                }`}
              >
                <span className="console-ts">
                  {formatEventTime(ev.created_at)}
                </span>
                {isDistributed ? (
                  <span className="console-rank-tag">{rankLabel}</span>
                ) : null}
                <span className={`console-tag ${tag.tone}`} title={ev.event_type}>
                  {tag.label}
                </span>
                <span className="console-msg">{ev.message}</span>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
