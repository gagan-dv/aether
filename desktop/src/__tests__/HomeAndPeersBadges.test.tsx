import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HomeView } from '../components/HomeView';
import { PeersView } from '../components/PeersView';
import {
  ClusterSyncProvider,
  type ClusterSyncAdapter,
} from '../context/ClusterSyncContext';
import { workersApi } from '../services/workersApi';
import type {
  FriendsSnapshot,
  JobDetail,
  PeerGpu,
  TrustedFriend,
  User,
} from '../types/aether';
import { resolvePeerStatus } from '../utils/peerStatus';

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function makeUser(): User {
  return {
    id: 'user-self',
    name: 'Aarav',
    email: 'aarav@example.com',
    aether_id: 'AETH-SELF-0001',
    node_label: 'aarav-node',
    created_at: '2026-12-16T00:00:00Z',
  };
}

function makeFriend(overrides: Partial<TrustedFriend> = {}): TrustedFriend {
  return {
    friendship_id: 'fr-1',
    peer_id: 'user-rohan',
    name: 'Rohan',
    aether_id: 'AETH-ROHN-1111',
    node_label: 'rohan-node',
    connected_at: '2026-12-16T00:00:00Z',
    active_jobs_count: 0,
    has_active_job: false,
    ...overrides,
  };
}

function makePeerGpu(overrides: Partial<PeerGpu> = {}): PeerGpu {
  return {
    id: 'gpu-1',
    worker_id: 'worker-rohan',
    worker_name: 'rohan-rtx',
    owner_name: 'Rohan',
    owner_aether_id: 'AETH-ROHN-1111',
    gpu_name: 'NVIDIA GeForce RTX 4070',
    free_vram_mb: 11200,
    total_vram_mb: 12288,
    utilization_percent: 5,
    availability: 'available',
    last_seen: '2026-12-16T05:00:00Z',
    advertised_host: '100.64.0.12',
    ...overrides,
  };
}

function makeAdapter(
  friends: FriendsSnapshot,
  peerGpus: PeerGpu[],
): ClusterSyncAdapter {
  return {
    listJobs: vi.fn().mockResolvedValue({ sent_jobs: [], received_jobs: [] }),
    getJob: vi.fn().mockResolvedValue({} as JobDetail),
    getAllJobEvents: vi.fn().mockResolvedValue({ events: [] }),
    openJobLogStream: vi.fn(() => () => {}),
    respondToJob: vi.fn(),
    stopJob: vi.fn(),
    getAvailablePeerGpus: vi.fn().mockResolvedValue(peerGpus),
    getFriendsSnapshot: vi.fn().mockResolvedValue(friends),
    getLocalWorkerState: vi.fn().mockResolvedValue({
      localGpu: {
        worker_id: null,
        gpu_name: 'No Local GPU Worker Registered',
        architecture: 'offline',
        worker_name: 'unregistered',
        hostname: null,
        advertised_host: null,
        cuda_version: 'NVML offline',
        available_vram_mb: 0,
        total_vram_mb: 0,
        utilization_percent: 0,
        temperature_c: null,
        sharing_enabled: false,
        worker_status: 'offline',
        listen_port: null,
      },
      localWorker: null,
    }),
    toggleGpuSharing: vi.fn(),
  };
}

describe('Unified peer status, Run Job actions, and Recent Jobs badge hierarchy', () => {
  it('computes identical Busy / Ready / Offline status from has_active_job and gpu availability', () => {
    const readyGpu = makePeerGpu({ availability: 'available' });
    const inUseGpu = makePeerGpu({ availability: 'in_use' });
    const offlineGpu = makePeerGpu({ availability: 'offline' });
    const idleFriend = makeFriend({ has_active_job: false });
    const activeFriend = makeFriend({
      has_active_job: true,
      active_jobs_count: 1,
    });

    expect(resolvePeerStatus({ gpu: readyGpu, friend: idleFriend })).toBe('ready');
    expect(resolvePeerStatus({ gpu: readyGpu, friend: activeFriend })).toBe('busy');
    expect(resolvePeerStatus({ gpu: inUseGpu, friend: idleFriend })).toBe('busy');
    expect(resolvePeerStatus({ gpu: null, friend: activeFriend })).toBe('busy');
    expect(resolvePeerStatus({ gpu: null, friend: idleFriend })).toBe('offline');
    expect(resolvePeerStatus({ gpu: offlineGpu, friend: activeFriend })).toBe('offline');
  });

  it('shows Busy (never Ready/Available/Online · Shared) and hides Run Job in PeersView when active', async () => {
    const activeFriend = makeFriend({
      has_active_job: true,
      active_jobs_count: 1,
    });
    const offlineFriend = makeFriend({
      friendship_id: 'fr-2',
      peer_id: 'user-meera',
      name: 'Meera',
      aether_id: 'AETH-MERA-2222',
      has_active_job: false,
    });
    const gpuAvailable = makePeerGpu({ availability: 'available' });

    const adapter = makeAdapter(
      {
        friends: [activeFriend, offlineFriend],
        incoming_requests: [],
        outgoing_requests: [],
      },
      [gpuAvailable],
    );

    const { container: peersContainer } = render(
      <ClusterSyncProvider user={makeUser()} adapter={adapter} pollIntervalMs={60_000}>
        <PeersView user={makeUser()} onSubmitJobToWorker={vi.fn()} />
      </ClusterSyncProvider>,
    );

    const busyBadges = await screen.findAllByText('Busy');
    expect(busyBadges).toHaveLength(1);
    expect(screen.getByText('Offline')).toBeTruthy();
    expect(screen.queryByText('Online · Shared')).toBeNull();
    expect(screen.queryByText('In Use')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Run Job' })).toBeNull();
    expect(
      peersContainer.querySelector('.peer-status-pill.is-busy'),
    ).not.toBeNull();
  });

  it('shows Ready and fires Run Job with worker_id in PeersView', async () => {
    const idleFriend = makeFriend({ has_active_job: false });
    const gpuAvailable = makePeerGpu({ availability: 'available' });
    const onRunFromPeers = vi.fn();
    const adapter = makeAdapter(
      {
        friends: [idleFriend],
        incoming_requests: [],
        outgoing_requests: [],
      },
      [gpuAvailable],
    );

    const { container: peersContainer } = render(
      <ClusterSyncProvider user={makeUser()} adapter={adapter} pollIntervalMs={60_000}>
        <PeersView user={makeUser()} onSubmitJobToWorker={onRunFromPeers} />
      </ClusterSyncProvider>,
    );
    const readyBadges = await screen.findAllByText('Ready');
    expect(readyBadges).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: 'Run Job' }));
    expect(onRunFromPeers).toHaveBeenCalledWith('worker-rohan');
    expect(
      peersContainer.querySelector('.peer-status-pill.is-ready'),
    ).not.toBeNull();
  });

  it('displays hardware runtime pills and Tailscale reachability latency badge in PeersView', async () => {
    const idleFriend = makeFriend({ has_active_job: false });
    const richGpu = makePeerGpu({
      availability: 'available',
      advertised_host: '100.64.0.12',
      compute_capability: '8.9',
      driver_version: '570.133.20',
      cuda_version: 'CUDA 12.8',
      pytorch_version: '2.6.0',
    });

    const reachSpy = vi.spyOn(workersApi, 'checkPeerReachability').mockResolvedValue({
      worker_id: 'worker-rohan',
      advertised_host: '100.64.0.12',
      listen_port: 8765,
      network_class: 'tailscale',
      reachable: true,
      latency_ms: 9,
      probe_mode: 'tcp_rst',
      control_plane_rtt_ms: 14,
    });

    const adapter = makeAdapter(
      {
        friends: [idleFriend],
        incoming_requests: [],
        outgoing_requests: [],
      },
      [richGpu],
    );

    render(
      <ClusterSyncProvider user={makeUser()} adapter={adapter} pollIntervalMs={60_000}>
        <PeersView user={makeUser()} onSubmitJobToWorker={vi.fn()} />
      </ClusterSyncProvider>,
    );

    fireEvent.click(await screen.findByRole('button', { name: 'More actions for Rohan' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Details' }));
    expect(await screen.findByText('CC 8.9')).toBeTruthy();
    expect(screen.getByText('Driver 570.133.20')).toBeTruthy();
    expect(screen.getByText('CUDA 12.8')).toBeTruthy();
    expect(screen.getByText('PyTorch 2.6.0')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'More actions for Rohan' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Test Reachability' }));
    expect(await screen.findByText('9 ms · Private Mesh')).toBeTruthy();
    expect(reachSpy).toHaveBeenCalledWith('worker-rohan');
  });

  it('keeps an online peer Ready with control-plane badge when direct TCP probe is unreachable', async () => {
    const idleFriend = makeFriend({ has_active_job: false });
    const gpu = makePeerGpu({ availability: 'available', advertised_host: '203.0.113.5' });

    vi.spyOn(workersApi, 'checkPeerReachability').mockResolvedValue({
      worker_id: 'worker-rohan',
      advertised_host: '203.0.113.5',
      listen_port: 8765,
      network_class: 'wan',
      reachable: false,
      latency_ms: null,
      probe_mode: 'unreachable',
    });

    const adapter = makeAdapter(
      {
        friends: [idleFriend],
        incoming_requests: [],
        outgoing_requests: [],
      },
      [gpu],
    );

    const { container } = render(
      <ClusterSyncProvider user={makeUser()} adapter={adapter} pollIntervalMs={60_000}>
        <PeersView user={makeUser()} onSubmitJobToWorker={vi.fn()} />
      </ClusterSyncProvider>,
    );

    expect(await screen.findByText('Ready')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'More actions for Rohan' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Test Reachability' }));
    expect(await screen.findByText('Control plane · Online')).toBeTruthy();
    expect(screen.queryByText(/Unreachable/)).toBeNull();
    expect(container.querySelector('.reachability-pill.is-info')).not.toBeNull();
    expect(screen.getByRole('button', { name: 'Run Job' })).toBeTruthy();
  });

  it('keeps Add Peer compact without format chip, softens Unfriend, and shows GPU/fallback metadata for Busy and Offline peers', async () => {
    const busyFriend = makeFriend({
      friendship_id: 'fr-busy',
      peer_id: 'user-busy',
      name: 'Rohan',
      aether_id: 'AETH-ROHN-1111',
      has_active_job: true,
      active_jobs_count: 1,
    });
    const offlineWithGpu = makeFriend({
      friendship_id: 'fr-off-gpu',
      peer_id: 'user-off-gpu',
      name: 'Kabir',
      aether_id: 'AETH-KABR-3333',
      node_label: 'kabir-node',
      has_active_job: false,
    });
    const offlineNoGpu = makeFriend({
      friendship_id: 'fr-off-none',
      peer_id: 'user-off-none',
      name: 'Meera',
      aether_id: 'AETH-MERA-2222',
      node_label: 'meera-node',
      has_active_job: false,
    });

    const busyGpu = makePeerGpu({
      availability: 'in_use',
      worker_name: 'rohan-rtx',
      gpu_name: 'NVIDIA GeForce RTX 4070',
      free_vram_mb: 2048,
      total_vram_mb: 12288,
      cuda_version: 'CUDA 12.8',
    });
    const offlineGpu = makePeerGpu({
      id: 'gpu-kabir',
      worker_id: 'worker-kabir',
      worker_name: 'kabir-3060',
      owner_name: 'Kabir',
      owner_aether_id: 'AETH-KABR-3333',
      gpu_name: 'NVIDIA GeForce RTX 3060',
      free_vram_mb: 0,
      total_vram_mb: 12288,
      availability: 'offline',
      cuda_version: 'CUDA 12.4',
    });

    const adapter = makeAdapter(
      {
        friends: [busyFriend, offlineWithGpu, offlineNoGpu],
        incoming_requests: [],
        outgoing_requests: [],
      },
      [busyGpu, offlineGpu],
    );

    const { container } = render(
      <ClusterSyncProvider user={makeUser()} adapter={adapter} pollIntervalMs={60_000}>
        <PeersView user={makeUser()} onSubmitJobToWorker={vi.fn()} />
      </ClusterSyncProvider>,
    );

    expect(await screen.findByText('Friends & Shared GPUs')).toBeTruthy();
    expect(container.querySelector('.lookup-format-chip')).toBeNull();
    expect(screen.queryByText('AETH-XXXX-XXXX')).toBeNull();
    expect(screen.queryByText(/trusted ·/)).toBeNull();
    const sideColumn = container.querySelector('.peers-side-column');
    expect(sideColumn?.querySelector('[aria-label="Exact Aether ID lookup"]')).not.toBeNull();
    expect(sideColumn?.querySelector('[aria-label="Friend requests"]')).toBeNull();
    expect(screen.getByRole('tab', { name: /Friends/ })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Incoming' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Outgoing' })).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: 'Incoming' }));
    expect(screen.getByText('No pending requests')).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: 'Outgoing' }));
    expect(screen.getByText('No pending requests')).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: /Friends/ }));

    const busyHardware = screen.getByText('RTX 4070 · 2.0 / 12.0 GB free');
    expect(busyHardware).toBeTruthy();
    expect(busyHardware.getAttribute('title')).toBe('Host: rohan-node · Worker: rohan-rtx');
    expect(screen.queryByText(/rohan-rtx ·/)).toBeNull();
    expect(screen.queryByText('Host: rohan-node')).toBeNull();
    expect(screen.getByText('1 active job')).toBeTruthy();
    expect(screen.queryByText('CUDA 12.8')).toBeNull();
    const offlineHardware = screen.getByText('RTX 3060 · 12.0 GB');
    expect(offlineHardware).toBeTruthy();
    expect(offlineHardware.getAttribute('title')).toBe('Host: kabir-node · Worker: kabir-3060');
    expect(screen.queryByText(/kabir-3060 ·/)).toBeNull();
    expect(screen.getByText('No live GPU telemetry')).toBeTruthy();

    // Expand details via More actions menu for Rohan.
    fireEvent.click(screen.getByRole('button', { name: 'More actions for Rohan' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Details' }));
    expect(screen.getByText('Host: rohan-node')).toBeTruthy();
    expect(screen.getByText('CUDA 12.8')).toBeTruthy();

    // Unfriend is tucked inside the subtle More actions menu.
    fireEvent.click(screen.getByRole('button', { name: 'More actions for Rohan' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Unfriend' }));
    expect(screen.getByRole('button', { name: 'Confirm' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeTruthy();
  });

  it('uses human-friendly Home labels, deduplicates top-strip VRAM, and excludes fake radar slots and self', async () => {
    const selfUser = makeUser();
    const selfFriend = makeFriend({
      friendship_id: 'fr-self',
      peer_id: selfUser.id,
      name: selfUser.name,
      aether_id: selfUser.aether_id,
    });
    const jibinFriend = makeFriend({
      friendship_id: 'fr-jibin',
      peer_id: 'user-jibin',
      name: 'jibin',
      aether_id: 'AETH-JIBN-9999',
      has_active_job: false,
    });
    const jibinGpu = makePeerGpu({
      id: 'gpu-jibin',
      worker_id: 'worker-jibin',
      worker_name: 'test-LOQ-15ARP9-gpu',
      owner_name: 'jibin',
      owner_aether_id: 'AETH-JIBN-9999',
      gpu_name: 'NVIDIA GeForce RTX 4050 Laptop GPU',
      free_vram_mb: 5530,
      total_vram_mb: 6144,
      utilization_percent: 8,
    });

    const adapter = makeAdapter(
      {
        friends: [selfFriend, jibinFriend],
        incoming_requests: [],
        outgoing_requests: [],
      },
      [jibinGpu],
    );
    adapter.getLocalWorkerState = vi.fn().mockResolvedValue({
      localGpu: {
        worker_id: 'w-local',
        gpu_name: 'NVIDIA GeForce RTX 3050 Laptop GPU',
        architecture: 'Ampere',
        worker_name: 'local-3050',
        hostname: 'ryzen-box',
        advertised_host: '100.64.0.2',
        cuda_version: 'CUDA 13.2',
        available_vram_mb: 3200,
        total_vram_mb: 4096,
        utilization_percent: 12,
        temperature_c: 44,
        sharing_enabled: true,
        worker_status: 'online_ready',
        listen_port: 8765,
      },
      localWorker: null,
    });

    const { container } = render(
      <ClusterSyncProvider user={selfUser} adapter={adapter} pollIntervalMs={60_000}>
        <HomeView
          user={selfUser}
          onSelectJob={vi.fn()}
          onNewJob={vi.fn()}
          onSubmitJobToWorker={vi.fn()}
          onOpenPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    expect((await screen.findAllByText('This PC')).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText('Peer Network')).toBeNull();
    expect(screen.queryByText(/Local Node/)).toBeNull();
    expect(screen.getAllByText('RTX 3050 Laptop').length).toBeGreaterThanOrEqual(1);

    // Unified Home combines This PC + Friends & Shared GPUs + Network Topology, with no duplicate top VRAM strip, no old radar, and no Jobs table.
    expect(container.querySelector('.local-node-strip')).toBeNull();
    expect(container.querySelectorAll('.home-vram-panel')).toHaveLength(1);
    expect(screen.getByText('VRAM Memory Usage')).toBeTruthy();
    expect(container.querySelector('.peer-mesh-svg')).toBeNull();
    expect(container.querySelector('.mesh-peer-node.is-ghost')).toBeNull();
    expect(screen.queryByText(/PEER-0/)).toBeNull();
    expect(await screen.findByText('Friends & Shared GPUs')).toBeTruthy();
    expect(screen.getAllByText('jibin').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('RTX 4050 Laptop · 5.4 / 6.0 GB free')).toBeTruthy();
    expect(screen.queryByText(/test-LOQ-15ARP9-gpu/)).toBeNull();
    expect(screen.getByText('Add Peer')).toBeTruthy();
    expect(screen.queryByText('Requests')).toBeNull();
    expect(screen.getByText('Network Topology')).toBeTruthy();
    expect(screen.getByText(/No active jobs/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'New Training Job' })).toBeTruthy();
  });
});
