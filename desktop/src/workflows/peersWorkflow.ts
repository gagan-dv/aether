import { getErrorMessage } from '../services/apiClient';
import type {
  PeerLookupResult,
  PeerReachabilityResult,
} from '../types/aether';
import { AETHER_ID_REGEX } from '../utils/domainPolicy';

export interface PeersWorkflowAdapter {
  lookupPeerByAetherId: (aetherId: string) => Promise<PeerLookupResult>;
  checkPeerReachability: (workerId: string) => Promise<PeerReachabilityResult>;
}

export function clearLookupFriendship(prev: PeerLookupResult): PeerLookupResult {
  return {
    ...prev,
    relationship_status: 'none',
    friendship_id: null,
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
      network_class: 'lan',
      reachable: false,
      latency_ms: null,
      probe_mode: 'unreachable',
    };
  }
}
