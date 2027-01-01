import { useMemo } from 'react';
import type {
  JobSummary,
  LocalGpuTelemetry,
  PeerGpu,
  TrustedFriend,
} from '../types/aether';
import {
  deriveLocalGpuMetrics,
  formatCompactGpuName,
  formatVramAvailabilityGb,
} from '../utils/format';
import { resolvePeerStatus, selectFriendPeerGpu } from '../utils/peerStatus';
import { trackCardSpotlight } from '../utils/spotlight';

interface NetworkTopologyCardProps {
  localGpu: LocalGpuTelemetry | null;
  friends: TrustedFriend[];
  peerGpus: PeerGpu[];
  activeJobs?: JobSummary[];
  onSubmitJobToWorker?: (workerId: string) => void;
}

const HUB = { x: 210, y: 46 } as const;
const LOCAL = { x: 82, y: 158 } as const;

function getPeerInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '??';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function resolvePeerPosition(index: number, total: number): { x: number; y: number } {
  if (total === 1) {
    return { x: 338, y: 158 };
  }
  const startY = 122;
  const endY = 186;
  const stepY = (endY - startY) / Math.max(1, total - 1);
  const y = startY + stepY * index;
  const x = index % 2 === 0 ? 344 : 292;
  return { x, y };
}

/**
 * Live inline-SVG network topology driven strictly by active Home state.
 */
export function NetworkTopologyCard({
  localGpu,
  friends,
  peerGpus,
  activeJobs = [],
  onSubmitJobToWorker,
}: NetworkTopologyCardProps) {
  const localMetrics = deriveLocalGpuMetrics(localGpu);
  const hasRunningJob = activeJobs.some((job) => job.status === 'running');
  const hasActiveDdp = activeJobs.some(
    (job) => job.status === 'running' && job.training_mode === 'distributed',
  );

  const runningWorkerIds = useMemo(() => {
    const ids = new Set<string>();
    for (const job of activeJobs) {
      if (job.status === 'running' && job.target_worker_id) {
        ids.add(job.target_worker_id);
      }
    }
    return ids;
  }, [activeJobs]);

  const peerNodes = useMemo(() => {
    return friends.map((friend, index) => {
      const liveGpu = selectFriendPeerGpu(peerGpus, friend.aether_id);
      const status = resolvePeerStatus({ gpu: liveGpu, friend });
      const isActiveJob =
        Boolean(friend.has_active_job) ||
        Boolean(liveGpu && runningWorkerIds.has(liveGpu.worker_id)) ||
        status === 'busy';
      const pos = resolvePeerPosition(index, friends.length);
      const tooltipParts = [friend.name];
      if (liveGpu && status !== 'offline') {
        const shortGpu = formatCompactGpuName(liveGpu.gpu_name);
        const vram = formatVramAvailabilityGb(liveGpu.total_vram_mb, liveGpu.free_vram_mb);
        tooltipParts.push(vram ? `${shortGpu} (${vram})` : shortGpu);
      } else {
        tooltipParts.push('Offline');
      }
      return {
        key: friend.friendship_id,
        name: friend.name,
        initials: getPeerInitials(friend.name),
        status,
        isActiveJob,
        liveGpu,
        pos,
        tooltip: tooltipParts.join(' · '),
        canRunJob: status === 'ready' && Boolean(liveGpu && onSubmitJobToWorker),
      };
    });
  }, [friends, peerGpus, runningWorkerIds, onSubmitJobToWorker]);

  const localTone = localMetrics.isOffline
    ? 'is-offline'
    : hasRunningJob
      ? 'is-active'
      : localMetrics.isSharingEnabled
        ? 'is-online'
        : 'is-paused';

  const localPathD = `M ${HUB.x} ${HUB.y} Q 130 92 ${LOCAL.x} ${LOCAL.y}`;
  const onlineCount = peerNodes.filter((p) => p.status !== 'offline').length;

  return (
    <section
      className="panel-card bento-card network-topology-card"
      onMouseMove={trackCardSpotlight}
      aria-label="Network Topology"
    >
      <div className="panel-header">
        <div className="panel-title-group">
          <h2 className="panel-title">Network Topology</h2>
        </div>
        <span className="topology-summary mono-data">
          {onlineCount}/{peerNodes.length} online
        </span>
      </div>

      <div className="topology-canvas-wrap">
        <svg
          className="topology-svg"
          viewBox="0 0 420 220"
          preserveAspectRatio="xMidYMid meet"
          role="img"
          aria-label="Live topology connecting This PC, Control Plane, and friends"
        >
          <defs>
            <path id="topo-local-path" d={localPathD} />
            <path id="topo-local-path-rev" d={`M ${LOCAL.x} ${LOCAL.y} Q 130 92 ${HUB.x} ${HUB.y}`} />
            {peerNodes.map((node) => {
              const ctrlX = (HUB.x + node.pos.x) / 2 + 12;
              const ctrlY = (HUB.y + node.pos.y) / 2 - 14;
              return (
                <g key={`defs-${node.key}`}>
                  <path
                    id={`topo-edge-${node.key}`}
                    d={`M ${HUB.x} ${HUB.y} Q ${ctrlX} ${ctrlY} ${node.pos.x} ${node.pos.y}`}
                  />
                  <path
                    id={`topo-edge-rev-${node.key}`}
                    d={`M ${node.pos.x} ${node.pos.y} Q ${ctrlX} ${ctrlY} ${HUB.x} ${HUB.y}`}
                  />
                  <path
                    id={`topo-ddp-${node.key}`}
                    d={`M ${LOCAL.x} ${LOCAL.y} Q 210 202 ${node.pos.x} ${node.pos.y}`}
                  />
                </g>
              );
            })}
          </defs>

          {/* Connection: Control Plane <-> This PC (always animated) */}
          <path d={localPathD} className={`topo-link ${localTone}`} />
          <path
            d={localPathD}
            className={`topo-pulse ${hasRunningJob ? 'is-active' : localMetrics.isOffline ? 'is-heartbeat-idle' : 'is-online'}`}
          />
          <circle
            r={hasRunningJob ? '3.4' : '2.8'}
            className={`topo-packet ${hasRunningJob ? 'is-active' : localMetrics.isOffline ? 'is-heartbeat-idle' : 'is-online'}`}
          >
            <animateMotion
              dur={hasRunningJob ? '1.35s' : localMetrics.isOffline ? '3.4s' : '2.2s'}
              repeatCount="indefinite"
            >
              <mpath href="#topo-local-path-rev" />
            </animateMotion>
          </circle>
          {hasRunningJob ? (
            <circle r="3" className="topo-packet is-active-alt">
              <animateMotion dur="1.35s" begin="0.68s" repeatCount="indefinite">
                <mpath href="#topo-local-path" />
              </animateMotion>
            </circle>
          ) : null}

          {/* Connections: Control Plane <-> Friends */}
          {peerNodes.map((node, idx) => {
            const ctrlX = (HUB.x + node.pos.x) / 2 + 12;
            const ctrlY = (HUB.y + node.pos.y) / 2 - 14;
            const pathD = `M ${HUB.x} ${HUB.y} Q ${ctrlX} ${ctrlY} ${node.pos.x} ${node.pos.y}`;
            const lineTone =
              node.status === 'offline'
                ? 'is-offline'
                : node.isActiveJob
                  ? 'is-active'
                  : 'is-online';
            const packetDur = node.isActiveJob ? '1.25s' : '2.4s';
            const beginOffset = `${(-idx * 0.65).toFixed(2)}s`;
            return (
              <g key={`edge-${node.key}`}>
                <path d={pathD} className={`topo-link ${lineTone}`} />
                {node.status !== 'offline' ? (
                  <>
                    <path
                      d={pathD}
                      className={`topo-pulse ${node.isActiveJob ? 'is-active' : 'is-online'}`}
                      style={{ animationDelay: beginOffset }}
                    />
                    <circle
                      r={node.isActiveJob ? '3.2' : '2.8'}
                      className={`topo-packet ${node.isActiveJob ? 'is-active' : 'is-online'}`}
                    >
                      <animateMotion
                        dur={packetDur}
                        begin={beginOffset}
                        repeatCount="indefinite"
                      >
                        <mpath href={`#topo-edge-${node.key}`} />
                      </animateMotion>
                    </circle>
                    {node.isActiveJob ? (
                      <circle r="2.8" className="topo-packet is-active-alt">
                        <animateMotion
                          dur={packetDur}
                          begin={`${(0.62 - idx * 0.65).toFixed(2)}s`}
                          repeatCount="indefinite"
                        >
                          <mpath href={`#topo-edge-rev-${node.key}`} />
                        </animateMotion>
                      </circle>
                    ) : null}
                  </>
                ) : null}
                {node.isActiveJob && hasActiveDdp ? (
                  <>
                    <path
                      d={`M ${LOCAL.x} ${LOCAL.y} Q 210 202 ${node.pos.x} ${node.pos.y}`}
                      className="topo-link is-ddp"
                    />
                    <circle r="2.8" className="topo-packet is-ddp">
                      <animateMotion dur="1.15s" repeatCount="indefinite">
                        <mpath href={`#topo-ddp-${node.key}`} />
                      </animateMotion>
                    </circle>
                  </>
                ) : null}
              </g>
            );
          })}

          {/* Control Plane Hub with continuous breathing radar pulse */}
          <g className="topo-node is-hub">
            <title>Control Plane · Connected</title>
            <circle cx={HUB.x} cy={HUB.y} r="20" className="topo-hub-radar" />
            <circle cx={HUB.x} cy={HUB.y} r="20" className="topo-hub-radar is-delayed" />
            <circle cx={HUB.x} cy={HUB.y} r="20" className="topo-ring is-hub" />
            <circle cx={HUB.x} cy={HUB.y} r="7" className="topo-core is-hub" />
            <text x={HUB.x} y={HUB.y - 26} textAnchor="middle" className="topo-label">
              Control Plane
            </text>
          </g>

          {/* This PC Node */}
          <g className={`topo-node ${localTone}`}>
            <title>This PC · {localMetrics.gpuLabel} ({localMetrics.statusLabel})</title>
            <circle cx={LOCAL.x} cy={LOCAL.y} r="22" className={`topo-ring ${localTone}`} />
            <circle cx={LOCAL.x} cy={LOCAL.y} r="7" className={`topo-core ${localTone}`} />
            <text x={LOCAL.x} y={LOCAL.y + 36} textAnchor="middle" className="topo-label">
              This PC
            </text>
            <text x={LOCAL.x} y={LOCAL.y + 50} textAnchor="middle" className="topo-sublabel">
              {localMetrics.gpuLabel}
            </text>
          </g>

          {/* Friend Peer Nodes */}
          {peerNodes.map((node) => {
            const nodeTone =
              node.status === 'offline'
                ? 'is-offline'
                : node.isActiveJob
                  ? 'is-active'
                  : 'is-online';
            return (
              <g
                key={node.key}
                className={`topo-node ${nodeTone}${node.canRunJob ? ' is-clickable' : ''}`}
                onClick={() => {
                  if (node.canRunJob && node.liveGpu && onSubmitJobToWorker) {
                    onSubmitJobToWorker(node.liveGpu.worker_id);
                  }
                }}
              >
                <title>{node.tooltip}</title>
                <circle cx={node.pos.x} cy={node.pos.y} r="18" className={`topo-ring ${nodeTone}`} />
                <text
                  x={node.pos.x}
                  y={node.pos.y + 4}
                  textAnchor="middle"
                  className="topo-initials"
                >
                  {node.initials}
                </text>
                <text
                  x={node.pos.x}
                  y={node.pos.y + 32}
                  textAnchor="middle"
                  className="topo-label"
                >
                  {node.name}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
    </section>
  );
}
