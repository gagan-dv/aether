import { Cpu, Network } from 'lucide-react';
import type {
  LocalGpuTelemetry,
  PeerGpu,
  TrustedFriend,
  User,
} from '../types/aether';
import { formatCompactGpuName } from '../utils/format';
import { trackCardSpotlight } from '../utils/spotlight';

interface ClusterTopologyCardProps {
  user: User;
  localGpu: LocalGpuTelemetry;
  friends: TrustedFriend[];
  peerGpus: PeerGpu[];
  onOpenPeers: () => void;
}

interface TopologyPeerNode {
  key: string;
  name: string;
  gpuLabel: string;
  statusTone: 'is-online' | 'is-busy' | 'is-offline';
}

type OrbitalSlot = 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right';

const MAX_VISIBLE_ORBIT_PEERS = 4;

const SLOT_COORDS: Record<
  OrbitalSlot,
  {
    anchorX: number;
    anchorY: number;
    ctrl1X: number;
    ctrl1Y: number;
    ctrl2X: number;
    ctrl2Y: number;
  }
> = {
  'top-left': {
    anchorX: 118,
    anchorY: 58,
    ctrl1X: 170,
    ctrl1Y: 86,
    ctrl2X: 142,
    ctrl2Y: 64,
  },
  'top-right': {
    anchorX: 262,
    anchorY: 58,
    ctrl1X: 210,
    ctrl1Y: 86,
    ctrl2X: 238,
    ctrl2Y: 64,
  },
  'bottom-left': {
    anchorX: 118,
    anchorY: 160,
    ctrl1X: 170,
    ctrl1Y: 132,
    ctrl2X: 142,
    ctrl2Y: 154,
  },
  'bottom-right': {
    anchorX: 262,
    anchorY: 160,
    ctrl1X: 210,
    ctrl1Y: 132,
    ctrl2X: 238,
    ctrl2Y: 154,
  },
};

function selectOrbitalSlots(count: number): OrbitalSlot[] {
  if (count <= 1) return ['top-left'];
  if (count === 2) return ['top-left', 'bottom-right'];
  if (count === 3) return ['top-left', 'top-right', 'bottom-left'];
  return ['top-left', 'top-right', 'bottom-left', 'bottom-right'];
}

export function ClusterTopologyCard({
  user,
  localGpu,
  friends,
  peerGpus,
  onOpenPeers,
}: ClusterTopologyCardProps) {
  const peerGpuByAetherId = new Map<string, PeerGpu>();
  for (const gpu of peerGpus) {
    if (!peerGpuByAetherId.has(gpu.owner_aether_id)) {
      peerGpuByAetherId.set(gpu.owner_aether_id, gpu);
    }
  }

  const combinedNodes: TopologyPeerNode[] = [];
  const coveredAetherIds = new Set<string>();

  for (const friend of friends) {
    const liveGpu = peerGpuByAetherId.get(friend.aether_id);
    coveredAetherIds.add(friend.aether_id);
    const statusTone: TopologyPeerNode['statusTone'] = liveGpu
      ? liveGpu.availability === 'available'
        ? 'is-online'
        : liveGpu.availability === 'in_use'
          ? 'is-busy'
          : 'is-offline'
      : 'is-offline';

    combinedNodes.push({
      key: friend.friendship_id,
      name: friend.name,
      gpuLabel: liveGpu
        ? formatCompactGpuName(liveGpu.gpu_name)
        : 'Worker offline',
      statusTone,
    });
  }

  for (const gpu of peerGpus) {
    if (coveredAetherIds.has(gpu.owner_aether_id)) continue;
    combinedNodes.push({
      key: gpu.id,
      name: gpu.worker_name,
      gpuLabel: formatCompactGpuName(gpu.gpu_name),
      statusTone:
        gpu.availability === 'available'
          ? 'is-online'
          : gpu.availability === 'in_use'
            ? 'is-busy'
            : 'is-offline',
    });
  }

  const sortedNodes = [...combinedNodes].sort((a, b) => {
    const rank = { 'is-online': 0, 'is-busy': 1, 'is-offline': 2 };
    return rank[a.statusTone] - rank[b.statusTone];
  });

  const visibleNodes = sortedNodes.slice(0, MAX_VISIBLE_ORBIT_PEERS);
  const hiddenCount = Math.max(0, sortedNodes.length - visibleNodes.length);
  const onlineCount = sortedNodes.filter(
    (n) => n.statusTone !== 'is-offline',
  ).length;
  const busyCount = sortedNodes.filter((n) => n.statusTone === 'is-busy').length;
  const washClass =
    busyCount > 0 ? ' is-wash-indigo' : onlineCount > 0 ? ' is-wash-emerald' : '';

  const slots = selectOrbitalSlots(visibleNodes.length);
  const placedNodes = visibleNodes.map((node, index) => ({
    node,
    slot: slots[index],
  }));

  const localOnline = localGpu.worker_status !== 'offline';
  const localTone = !localOnline
    ? 'is-offline'
    : localGpu.sharing_enabled
      ? 'is-armed'
      : 'is-standby';

  return (
    <section
      className={`panel-card bento-card topology-card${washClass}`}
      onMouseMove={trackCardSpotlight}
      aria-label="Live peer cluster topology"
    >
      <div className="panel-header">
        <div className="panel-title-group">
          <h2 className="panel-title">Cluster Topology</h2>
          <span className="panel-count mono-data">
            {sortedNodes.length === 0
              ? '0 peers'
              : `${onlineCount}/${sortedNodes.length} online`}
          </span>
        </div>

        <button
          type="button"
          className="btn-secondary panel-action-stub"
          onClick={onOpenPeers}
        >
          Manage Peers
        </button>
      </div>

      <div className="panel-body topology-body">
        {visibleNodes.length === 0 ? (
          <div className="empty-state topology-empty">
            <div className="empty-icon-frame">
              <Network size={18} strokeWidth={1.75} aria-hidden="true" />
            </div>
            <p className="empty-title">No trusted peers in mesh</p>
            <p className="empty-desc">
              Pair with a friend&apos;s Aether ID to map their workstation GPUs
              around your local hub.
            </p>
          </div>
        ) : (
          <>
            <div className="topology-stage">
              <svg
                className="topology-lines"
                viewBox="0 0 380 218"
                preserveAspectRatio="none"
                aria-hidden="true"
              >
                <circle cx="190" cy="109" r="46" className="topology-orbit-ring" />
                <circle cx="190" cy="109" r="78" className="topology-orbit-ring" />
                <circle cx="190" cy="109" r="112" className="topology-orbit-ring is-outer" />
                <line x1="16" y1="109" x2="364" y2="109" className="topology-axis-line" />
                <line x1="190" y1="8" x2="190" y2="210" className="topology-axis-line" />

                {placedNodes.map(({ node, slot }) => {
                  const coords = SLOT_COORDS[slot];
                  const pathD = `M 190 109 C ${coords.ctrl1X} ${coords.ctrl1Y}, ${coords.ctrl2X} ${coords.ctrl2Y}, ${coords.anchorX} ${coords.anchorY}`;
                  const isLive = node.statusTone !== 'is-offline';

                  return (
                    <g key={node.key}>
                      <path
                        d={pathD}
                        className={`topology-edge ${node.statusTone}`}
                      />
                      {isLive ? (
                        <path
                          d={pathD}
                          className={`topology-edge-flow ${node.statusTone}`}
                        />
                      ) : null}
                      <circle
                        cx={coords.anchorX}
                        cy={coords.anchorY}
                        r="3"
                        className={`topology-edge-dot ${node.statusTone}`}
                      />
                    </g>
                  );
                })}
              </svg>

              {placedNodes.map(({ node, slot }) => (
                <div
                  key={node.key}
                  className={`topology-peer-pill ${node.statusTone} slot-${slot}`}
                >
                  <span
                    className={`topology-dot ${node.statusTone}`}
                    aria-hidden="true"
                  />
                  <div className="topology-peer-copy">
                    <span className="topology-peer-name">{node.name}</span>
                    <span
                      className={`topology-peer-gpu${
                        node.statusTone !== 'is-offline' ? ' mono-data' : ''
                      }`}
                    >
                      {node.gpuLabel}
                    </span>
                  </div>
                </div>
              ))}

              <div className={`topology-hub-node ${localTone}`}>
                <div className="topology-hub-badge">
                  <Cpu size={15} strokeWidth={1.85} aria-hidden="true" />
                </div>
                <span className="topology-hub-name mono-data">
                  {localGpu.worker_id ? localGpu.worker_name : user.node_label}
                </span>
                <span className="topology-hub-sub">
                  {localGpu.sharing_enabled && localOnline
                    ? 'Sharing Armed'
                    : localOnline
                      ? 'Local Hub'
                      : 'Hub Offline'}
                </span>
              </div>
            </div>

            {hiddenCount > 0 ? (
              <div className="topology-overflow-note mono-data">
                +{hiddenCount} additional accepted peer
                {hiddenCount === 1 ? '' : 's'}
              </div>
            ) : null}
          </>
        )}
      </div>
    </section>
  );
}
