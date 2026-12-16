import type { LocalGpuTelemetry, PeerGpu, TrustedFriend, User } from '../types/aether';
import { formatCompactGpuName } from '../utils/format';
import { resolvePeerStatus, selectFriendPeerGpu } from '../utils/peerStatus';

interface ClusterTopologyCardProps {
  user: User;
  localGpu: LocalGpuTelemetry;
  friends: TrustedFriend[];
  peerGpus: PeerGpu[];
}

interface OrbitNode {
  key: string;
  label: string;
  sublabel: string;
  cx: number;
  cy: number;
  ctrlX: number;
  ctrlY: number;
  tone: 'ready' | 'busy' | 'offline' | 'ghost';
}

const ORBIT_SLOTS = [
  { cx: 140, cy: 100, ctrlX: 222, ctrlY: 168 },
  { cx: 140, cy: 264, ctrlX: 232, ctrlY: 204 },
  { cx: 500, cy: 100, ctrlX: 418, ctrlY: 168 },
  { cx: 500, cy: 264, ctrlX: 408, ctrlY: 204 },
] as const;

const CENTER_X = 320;
const CENTER_Y = 182;

/**
 * Animated Dracula-palette orbital SVG mesh showing Local Node and peer nodes.
 */
export function ClusterTopologyCard({
  user,
  localGpu,
  friends,
  peerGpus,
}: ClusterTopologyCardProps) {
  const combined: Array<{
    key: string;
    label: string;
    sublabel: string;
    tone: 'ready' | 'busy' | 'offline';
  }> = [];
  const covered = new Set<string>();

  for (const friend of friends) {
    const liveGpu = selectFriendPeerGpu(peerGpus, friend.aether_id);
    covered.add(friend.aether_id);
    const state = resolvePeerStatus({ gpu: liveGpu, friend });
    combined.push({
      key: friend.friendship_id,
      label: friend.name,
      sublabel: liveGpu ? formatCompactGpuName(liveGpu.gpu_name) : state === 'busy' ? 'Busy' : 'Offline',
      tone: state === 'ready' ? 'ready' : state === 'busy' ? 'busy' : 'offline',
    });
  }

  for (const gpu of peerGpus) {
    if (covered.has(gpu.owner_aether_id)) continue;
    const state = resolvePeerStatus({ gpu });
    combined.push({
      key: gpu.id,
      label: gpu.owner_name,
      sublabel: formatCompactGpuName(gpu.gpu_name),
      tone: state === 'ready' ? 'ready' : state === 'busy' ? 'busy' : 'offline',
    });
  }

  const ordered = [...combined].sort((a, b) => {
    const rank = { ready: 0, busy: 1, offline: 2 };
    return rank[a.tone] - rank[b.tone];
  });

  const nodes: OrbitNode[] = ORBIT_SLOTS.map((slot, idx) => {
    const peer = ordered[idx];
    if (peer) {
      return {
        ...slot,
        key: peer.key,
        label: peer.label,
        sublabel: peer.sublabel,
        tone: peer.tone,
      };
    }
    return {
      ...slot,
      key: `ghost-${idx}`,
      label: `PEER-0${idx + 1}`,
      sublabel: '',
      tone: 'ghost',
    };
  });

  const localOnline = localGpu.worker_status !== 'offline';
  const localTone = !localOnline
    ? 'offline'
    : localGpu.sharing_enabled
      ? 'ready'
      : 'paused';
  const localTitle = localGpu.worker_id ? 'Local Node' : user.node_label;

  return (
    <div className="peer-mesh-stage" role="img" aria-label="Peer network orbital mesh">
      <svg
        className="peer-mesh-svg"
        viewBox="0 0 640 364"
        preserveAspectRatio="xMidYMid meet"
        aria-hidden="true"
      >
        <defs>
          <radialGradient id="mesh-hub-glow" cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor="#8BE9FD" stopOpacity="0.28" />
            <stop offset="48%" stopColor="#BD93F9" stopOpacity="0.1" />
            <stop offset="100%" stopColor="#282A36" stopOpacity="0" />
          </radialGradient>
        </defs>

        {/* Concentric Dracula Cyan orbital rings */}
        <circle cx={CENTER_X} cy={CENTER_Y} r="172" className="mesh-orbit-ring is-outer" />
        <circle cx={CENTER_X} cy={CENTER_Y} r="126" className="mesh-orbit-ring" />
        <circle cx={CENTER_X} cy={CENTER_Y} r="78" className="mesh-orbit-ring is-inner" />
        <circle cx={CENTER_X} cy={CENTER_Y} r="110" fill="url(#mesh-hub-glow)" />

        {/* Subtle axes */}
        <line x1="60" y1={CENTER_Y} x2="580" y2={CENTER_Y} className="mesh-axis" />
        <line x1={CENTER_X} y1="14" x2={CENTER_X} y2="350" className="mesh-axis" />

        {/* Curved orbital links & animated pulses */}
        {nodes.map((node, idx) => {
          const pathD = `M ${CENTER_X} ${CENTER_Y} Q ${node.ctrlX} ${node.ctrlY} ${node.cx} ${node.cy}`;
          const isPulseActive = node.tone === 'ready' || node.tone === 'busy' || node.tone === 'ghost';
          return (
            <g key={`link-${node.key}`}>
              <path d={pathD} className={`mesh-link is-${node.tone}`} />
              {isPulseActive ? (
                <path
                  d={pathD}
                  className={`mesh-link-pulse is-${node.tone}`}
                  style={{
                    animationDuration: `${(3.6 + idx * 0.45).toFixed(2)}s`,
                    animationDelay: `${(-idx * 0.8).toFixed(2)}s`,
                  }}
                />
              ) : null}
            </g>
          );
        })}

        {/* Peer orbital nodes */}
        {nodes.map((node) => (
          <g key={node.key} className={`mesh-peer-node is-${node.tone}`}>
            <circle cx={node.cx} cy={node.cy} r="28" className="mesh-node-ring-outer" />
            <circle cx={node.cx} cy={node.cy} r="18" className="mesh-node-ring-inner" />
            <circle cx={node.cx} cy={node.cy} r="6.5" className="mesh-node-core" />
            <text
              x={node.cx}
              y={node.cy + 46}
              textAnchor="middle"
              className="mesh-node-label"
            >
              {node.label}
            </text>
            {node.sublabel ? (
              <text
                x={node.cx}
                y={node.cy + 62}
                textAnchor="middle"
                className="mesh-node-sublabel"
              >
                {node.sublabel}
              </text>
            ) : null}
          </g>
        ))}

        {/* Local Node center hub */}
        <g className={`mesh-hub-node is-${localTone}`}>
          <circle cx={CENTER_X} cy={CENTER_Y} r="36" className="mesh-hub-ring-outer" />
          <circle cx={CENTER_X} cy={CENTER_Y} r="25" className="mesh-hub-ring-mid" />
          <circle cx={CENTER_X} cy={CENTER_Y} r="15" className="mesh-hub-fill" />
          <circle cx={CENTER_X} cy={CENTER_Y} r="6.5" className="mesh-hub-core" />
          <text
            x={CENTER_X}
            y={CENTER_Y + 56}
            textAnchor="middle"
            className="mesh-hub-label"
          >
            {localTitle}
          </text>
        </g>
      </svg>
    </div>
  );
}
