import type {
  AuthResponse,
  FriendActionResult,
  FriendListResponse,
  FriendRelationshipStatus,
  FriendRequestDecision,
  FriendRequestRecord,
  FriendSearchResult,
  FriendsSnapshot,
  FriendSummary,
  LoginPayload,
  PeerLookupResult,
  PeerRelationshipStatus,
  RegisterPayload,
  SendFriendRequestPayload,
  TrustedFriend,
  User,
} from '../types/aether';
import {
  ApiError,
  authorizedRequestJson,
  deriveNodeLabel,
  persistToken,
  readStoredToken,
  requestJson,
} from './apiClient';

interface BackendAuthResponse {
  user: User;
  access_token: string;
  token_type?: string;
}

function mapFriendRelationshipStatus(
  status: FriendRelationshipStatus,
): PeerRelationshipStatus {
  if (status === 'accepted') return 'friends';
  if (status === 'pending_outgoing') return 'outgoing_pending';
  if (status === 'pending_incoming') return 'incoming_pending';
  return 'none';
}

function toBasePeerSummary(item: FriendSummary) {
  return {
    friendship_id: item.friendship_id,
    peer_id: item.user_id,
    name: item.name,
    aether_id: item.aether_id,
    node_label: deriveNodeLabel(item.name),
  };
}

function toFriendRequestRecord(item: FriendSummary): FriendRequestRecord {
  return {
    ...toBasePeerSummary(item),
    created_at: item.created_at,
  };
}

function toTrustedFriend(item: FriendSummary): TrustedFriend {
  const activeCount = item.active_jobs_count ?? 0;
  return {
    ...toBasePeerSummary(item),
    connected_at: item.created_at,
    active_jobs_count: activeCount,
    has_active_job: Boolean(item.has_active_job || activeCount > 0),
  };
}

function normalizeFriendRequestBody(
  target: string | SendFriendRequestPayload,
): Record<string, string> {
  if (typeof target === 'string') {
    return { aether_id: target.trim().toUpperCase() };
  }
  if ('aether_id' in target && typeof target.aether_id === 'string') {
    return { aether_id: target.aether_id.trim().toUpperCase() };
  }
  return { receiver_id: target.receiver_id };
}

async function requestRespondToFriend(
  friendshipId: string,
  decision: FriendRequestDecision,
): Promise<FriendActionResult> {
  return authorizedRequestJson<FriendActionResult>(
    `/api/v1/friends/requests/${encodeURIComponent(friendshipId)}/respond`,
    {
      method: 'POST',
      body: JSON.stringify({ decision }),
    },
  );
}

async function requestDeleteFriendship(friendshipId: string): Promise<void> {
  await authorizedRequestJson<{ detail: string }>(
    `/api/v1/friends/${encodeURIComponent(friendshipId)}`,
    { method: 'DELETE' },
  );
}

export const authAndPeersApi = {
  /**
   * Returns the active in-memory/persisted Bearer JWT if signed in.
   */
  getAccessToken(): string | null {
    return readStoredToken();
  },

  /**
   * Restores an active session by validating the stored Bearer JWT with GET /api/v1/auth/me.
   */
  async getSession(): Promise<AuthResponse | null> {
    const token = readStoredToken();
    if (!token) {
      return null;
    }

    try {
      const user = await requestJson<User>('/api/v1/auth/me', {
        method: 'GET',
        headers: {
          Authorization: `Bearer ${token}`,
        },
      });
      return { user, token };
    } catch (error) {
      if (error instanceof ApiError && error.code !== 'NETWORK_ERROR') {
        persistToken(null);
      }
      return null;
    }
  },

  /**
   * Registers a new Aether user through POST /api/v1/auth/register and stores the returned JWT.
   */
  async register(payload: RegisterPayload): Promise<AuthResponse> {
    const data = await requestJson<BackendAuthResponse>('/api/v1/auth/register', {
      method: 'POST',
      body: JSON.stringify({
        name: payload.name.trim(),
        email: payload.email.trim(),
        password: payload.password,
      }),
    });
    persistToken(data.access_token);
    return {
      user: data.user,
      token: data.access_token,
    };
  },

  /**
   * Authenticates an operator through POST /api/v1/auth/login and stores the returned JWT.
   */
  async login(payload: LoginPayload): Promise<AuthResponse> {
    const data = await requestJson<BackendAuthResponse>('/api/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({
        email: payload.email.trim(),
        password: payload.password,
      }),
    });
    persistToken(data.access_token);
    return {
      user: data.user,
      token: data.access_token,
    };
  },

  /**
   * Updates the signed-in operator's display name via PATCH /api/v1/auth/me.
   */
  async updateProfileName(name: string): Promise<User> {
    return authorizedRequestJson<User>('/api/v1/auth/me', {
      method: 'PATCH',
      body: JSON.stringify({ name: name.trim() }),
    });
  },

  /**
   * Invalidates the active Bearer JWT on the backend and clears local token storage.
   */
  async logout(options?: { baseUrl?: string; token?: string | null }): Promise<void> {
    const useExplicitToken = options !== undefined && 'token' in options;
    const token = useExplicitToken ? options.token : readStoredToken();
    if (!useExplicitToken) {
      persistToken(null);
    }
    if (!token) {
      return;
    }
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), 2500);
    try {
      await requestJson<{ detail: string }>(
        '/api/v1/auth/logout',
        {
          method: 'POST',
          signal: controller.signal,
          headers: {
            Authorization: `Bearer ${token}`,
          },
        },
        options?.baseUrl,
      );
    } catch {
      // Token is already cleared locally even if server revocation fails or token expired.
    } finally {
      window.clearTimeout(timeoutId);
    }
  },

  /**
   * Lists accepted friends and pending requests via GET /api/v1/friends.
   */
  async getFriendsSnapshot(): Promise<FriendsSnapshot> {
    const data = await authorizedRequestJson<FriendListResponse>('/api/v1/friends', {
      method: 'GET',
    });
    return {
      friends: data.friends.map(toTrustedFriend),
      incoming_requests: data.incoming_requests.map(toFriendRequestRecord),
      outgoing_requests: data.outgoing_requests.map(toFriendRequestRecord),
    };
  },

  /**
   * Exact-match peer search via GET /api/v1/friends/search?aether_id=...
   */
  async lookupPeerByAetherId(aetherId: string): Promise<PeerLookupResult> {
    const query = encodeURIComponent(aetherId.trim().toUpperCase());
    const result = await authorizedRequestJson<FriendSearchResult>(
      `/api/v1/friends/search?aether_id=${query}`,
      { method: 'GET' },
    );
    return {
      peer: {
        id: result.user_id,
        name: result.name,
        aether_id: result.aether_id,
        node_label: deriveNodeLabel(result.name),
      },
      relationship_status: mapFriendRelationshipStatus(result.relationship_status),
      friendship_id: result.friendship_id ?? null,
    };
  },

  /**
   * Sends a friend request to an exact Aether ID or receiver user ID via POST /api/v1/friends/requests.
   */
  async sendFriendRequest(
    target: string | SendFriendRequestPayload,
  ): Promise<FriendActionResult> {
    return authorizedRequestJson<FriendActionResult>('/api/v1/friends/requests', {
      method: 'POST',
      body: JSON.stringify(normalizeFriendRequestBody(target)),
    });
  },

  /**
   * Accepts an incoming friend request via POST /api/v1/friends/requests/{id}/respond.
   */
  async acceptFriendRequest(friendshipId: string): Promise<void> {
    await requestRespondToFriend(friendshipId, 'accepted');
  },

  /**
   * Rejects an incoming friend request via POST /api/v1/friends/requests/{id}/respond.
   */
  async rejectFriendRequest(friendshipId: string): Promise<void> {
    await requestRespondToFriend(friendshipId, 'rejected');
  },

  /**
   * Cancels an outgoing pending request via DELETE /api/v1/friends/{id}.
   */
  async cancelFriendRequest(friendshipId: string): Promise<void> {
    await requestDeleteFriendship(friendshipId);
  },

  /**
   * Unfriends an accepted peer via DELETE /api/v1/friends/{id}.
   */
  async unfriend(friendshipId: string): Promise<void> {
    await requestDeleteFriendship(friendshipId);
  },
};
