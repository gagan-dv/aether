import type { PeerGpu, TrustedFriend } from '../types/aether';

export type PeerDisplayStatus = 'ready' | 'busy' | 'paused' | 'offline';

export const PEER_STATUS_META: Record<
  PeerDisplayStatus,
  { label: string; toneClass: string }
> = {
  ready: { label: 'Ready', toneClass: 'is-ready' },
  busy: { label: 'Busy', toneClass: 'is-busy' },
  paused: { label: 'Paused', toneClass: 'is-paused' },
  offline: { label: 'Offline', toneClass: 'is-offline' },
};

/**
 * Indexes accepted friends by Aether ID for O(1) lookup across Home and Peers views.
 */
export function indexFriendsByAetherId(
  friends: TrustedFriend[],
): Map<string, TrustedFriend> {
  const map = new Map<string, TrustedFriend>();
  for (const friend of friends) {
    map.set(friend.aether_id, friend);
  }
  return map;
}

/**
 * Selects the primary live GPU entry for a friend, preferring available over busy/offline.
 */
export function selectFriendPeerGpu(
  peerGpus: PeerGpu[],
  ownerAetherId: string,
): PeerGpu | undefined {
  let fallback: PeerGpu | undefined;
  for (const gpu of peerGpus) {
    if (gpu.owner_aether_id !== ownerAetherId) continue;
    if (gpu.availability === 'available') return gpu;
    if (
      !fallback ||
      (gpu.availability === 'in_use' && fallback.availability === 'offline')
    ) {
      fallback = gpu;
    }
  }
  return fallback;
}

/**
 * Computes consistent peer/GPU availability across Home (Peer GPUs / Topology) and Peers (Friends).
 */
export function resolvePeerStatus({
  gpu,
  friend,
}: {
  gpu?: PeerGpu | null;
  friend?: TrustedFriend | null;
}): PeerDisplayStatus {
  if (!gpu) {
    return friend?.has_active_job ? 'busy' : 'offline';
  }
  if (gpu.availability === 'offline') {
    return 'offline';
  }
  if (friend?.has_active_job || gpu.availability !== 'available') {
    return 'busy';
  }
  return 'ready';
}
