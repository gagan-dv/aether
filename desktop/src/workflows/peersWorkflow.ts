import { getErrorMessage } from '../utils/errors';
import type {
  PeerLookupResult,
  PeerReachabilityResult,
} from '../types/aether';
import { AETHER_ID_REGEX } from '../utils/domainPolicy';
import { formatCompactGpuName, formatVramAvailabilityGb } from '../utils/format';
import type { PeerDisplayStatus } from '../utils/peerStatus';

export interface PeersWorkflowAdapter {
  lookupPeerByAetherId: (aetherId: string) => Promise<PeerLookupResult>;
  sendFriendRequest: (aetherId: string) => Promise<{ friendship_id: string }>;
  acceptFriendRequest: (friendshipId: string) => Promise<unknown>;
  rejectFriendRequest: (friendshipId: string) => Promise<unknown>;
  cancelFriendRequest: (friendshipId: string) => Promise<unknown>;
  unfriend: (friendshipId: string) => Promise<unknown>;
  checkPeerReachability: (workerId: string) => Promise<PeerReachabilityResult>;
}

export function clearLookupFriendship(prev: PeerLookupResult): PeerLookupResult {
  return {
    ...prev,
    relationship_status: 'none',
    friendship_id: null,
  };
}

export function markLookupFriends(prev: PeerLookupResult): PeerLookupResult {
  return {
    ...prev,
    relationship_status: 'friends',
  };
}

export function validateAetherIdLookup(
  rawInput: string,
  ownAetherId: string,
): { candidate: string; error: string | null } {
  const candidate = rawInput.trim().toUpperCase();
  if (!AETHER_ID_REGEX.test(candidate)) {
    return {
      candidate,
      error: 'Enter a valid Aether ID (format: AETH-XXXX-XXXX).',
    };
  }
  if (candidate === ownAetherId.toUpperCase()) {
    return {
      candidate,
      error: 'That is your own Aether ID.',
    };
  }
  return { candidate, error: null };
}

export type PeerLookupOutcome =
  | { kind: 'stale' }
  | { kind: 'invalid'; error: string }
  | { kind: 'ok'; result: PeerLookupResult }
  | { kind: 'error'; error: string };

/**
 * Race-guarded Aether ID lookup controller preventing stale responses from overwriting newer searches.
 */
export function createPeerLookupController(adapter: Pick<PeersWorkflowAdapter, 'lookupPeerByAetherId'>) {
  let seq = 0;

  return {
    invalidate() {
      seq += 1;
    },
    async lookup(rawInput: string, ownAetherId: string): Promise<PeerLookupOutcome> {
      const requestSeq = ++seq;
      const validation = validateAetherIdLookup(rawInput, ownAetherId);
      if (validation.error) {
        return { kind: 'invalid', error: validation.error };
      }
      try {
        const result = await adapter.lookupPeerByAetherId(validation.candidate);
        if (requestSeq !== seq) {
          return { kind: 'stale' };
        }
        return { kind: 'ok', result };
      } catch (error) {
        if (requestSeq !== seq) {
          return { kind: 'stale' };
        }
        return {
          kind: 'error',
          error: getErrorMessage(error, 'Lookup failed. Check backend connectivity.'),
        };
      }
    },
  };
}

export type PeerMutationOutcome =
  | { kind: 'ok'; friendshipId?: string }
  | { kind: 'error'; error: string };

export type PeerFriendshipAction = 'accept' | 'reject' | 'cancel' | 'unfriend';

const FRIENDSHIP_ACTION_FALLBACK: Record<PeerFriendshipAction, string> = {
  accept: 'Unable to accept request.',
  reject: 'Unable to reject request.',
  cancel: 'Unable to cancel request.',
  unfriend: 'Unable to remove friend.',
};

/**
 * Executes a friend-request send mutation via the injected workflow adapter.
 */
export async function executeSendFriendRequest(
  adapter: Pick<PeersWorkflowAdapter, 'sendFriendRequest'>,
  aetherId: string,
): Promise<PeerMutationOutcome> {
  try {
    const created = await adapter.sendFriendRequest(aetherId);
    return { kind: 'ok', friendshipId: created.friendship_id };
  } catch (error) {
    return {
      kind: 'error',
      error: getErrorMessage(error, 'Unable to send friend request.'),
    };
  }
}

/**
 * Executes accept/reject/cancel/unfriend mutations via the injected workflow adapter.
 */
export async function executeFriendshipAction(
  adapter: Pick<
    PeersWorkflowAdapter,
    'acceptFriendRequest' | 'rejectFriendRequest' | 'cancelFriendRequest' | 'unfriend'
  >,
  action: PeerFriendshipAction,
  friendshipId: string,
): Promise<PeerMutationOutcome> {
  try {
    switch (action) {
      case 'accept':
        await adapter.acceptFriendRequest(friendshipId);
        break;
      case 'reject':
        await adapter.rejectFriendRequest(friendshipId);
        break;
      case 'cancel':
        await adapter.cancelFriendRequest(friendshipId);
        break;
      case 'unfriend':
        await adapter.unfriend(friendshipId);
        break;
    }
    return { kind: 'ok', friendshipId };
  } catch (error) {
    return {
      kind: 'error',
      error: getErrorMessage(error, FRIENDSHIP_ACTION_FALLBACK[action]),
    };
  }
}

export interface PeerReachabilityBadge {
  label: string;
  tone: 'ok' | 'info' | 'fail';
  title: string;
}

/**
 * Formats peer reachability without marking an online, telemetry-reporting peer as failed.
 */
export function formatPeerReachabilityBadge(
  reachability: PeerReachabilityResult,
  peerStatus: PeerDisplayStatus,
  networkLabel: string,
): PeerReachabilityBadge {
  if (reachability.reachable) {
    const rttMs = reachability.latency_ms ?? reachability.control_plane_rtt_ms ?? 1;
    const detail =
      reachability.probe_mode === 'tcp_rst'
        ? 'host responded; DDP port idle'
        : 'TCP connected';
    return {
      label: `${rttMs} ms · ${networkLabel}`,
      tone: 'ok',
      title: `${reachability.advertised_host ?? 'peer'} (${detail})`,
    };
  }
  if (peerStatus !== 'offline') {
    return {
      label: 'Control plane · Online',
      tone: 'info',
      title:
        'Direct peer TCP (MASTER_ADDR/MASTER_PORT) is not reachable, but this peer is online via HTTPS control plane. Single-GPU jobs run normally; 2-node DDP requires direct TCP or port forwarding.',
    };
  }
  return {
    label: 'Offline · No heartbeat',
    tone: 'fail',
    title: 'Peer is not currently sending heartbeats to the control plane.',
  };
}

/**
 * Runs a peer reachability probe and converts transient network errors into a structured unreachable result.
 */
export async function probePeerReachability(
  adapter: Pick<PeersWorkflowAdapter, 'checkPeerReachability'>,
  workerId: string,
): Promise<PeerReachabilityResult> {
  try {
    return await adapter.checkPeerReachability(workerId);
  } catch {
    return {
      worker_id: workerId,
      advertised_host: null,
      listen_port: null,
      network_class: 'wan',
      reachable: false,
      latency_ms: null,
      probe_mode: 'unreachable',
    };
  }
}

/**
 * Formats a compact, vendor-stripped GPU and GB-consistent VRAM label for peer lists.
 */
export function formatGpuLabel(
  rawName: string,
  vramMb: number,
  freeMb?: number | null,
): string {
  const shortName = formatCompactGpuName(rawName) || rawName.trim() || 'GPU';
  const vramText = formatVramAvailabilityGb(vramMb, freeMb);
  return vramText ? `${shortName} · ${vramText}` : shortName;
}
