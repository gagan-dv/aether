import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NetworkTopologyCard } from '../components/NetworkTopologyCard';
import type { LocalGpuTelemetry, PeerGpu, TrustedFriend } from '../types/aether';

afterEach(() => {
  cleanup();
});

const localGpu: LocalGpuTelemetry = {
  worker_id: 'w-local',
  gpu_name: 'NVIDIA GeForce RTX 3050 Laptop GPU',
  architecture: 'Ampere',
  worker_name: 'ryzen-box',
  hostname: 'ryzen-box',
  advertised_host: '100.64.0.1',
  cuda_version: 'CUDA 13.2',
  available_vram_mb: 3200,
  total_vram_mb: 4096,
  utilization_percent: 10,
  temperature_c: 45,
  sharing_enabled: true,
  worker_status: 'online_ready',
  listen_port: 8765,
};

const friends: TrustedFriend[] = [
  {
    friendship_id: 'fr-1',
    peer_id: 'u-jibin',
    name: 'jibin',
    aether_id: 'AETH-JIBN-1111',
    node_label: 'jibin-node',
    connected_at: '2027-01-01T00:00:00Z',
    active_jobs_count: 0,
    has_active_job: false,
  },
  {
    friendship_id: 'fr-2',
    peer_id: 'u-meera',
    name: 'Meera',
    aether_id: 'AETH-MERA-2222',
    node_label: 'meera-node',
    connected_at: '2027-01-01T00:00:00Z',
    active_jobs_count: 0,
    has_active_job: false,
  },
];

const peerGpus: PeerGpu[] = [
  {
    id: 'gpu-1',
    worker_id: 'w-jibin',
    worker_name: 'test-LOQ-15ARP9-gpu',
    owner_name: 'jibin',
    owner_aether_id: 'AETH-JIBN-1111',
    gpu_name: 'NVIDIA GeForce RTX 4050 Laptop GPU',
    free_vram_mb: 5530,
    total_vram_mb: 6144,
    utilization_percent: 0,
    availability: 'available',
    last_seen: '2027-01-01T00:00:00Z',
    advertised_host: '100.64.0.2',
  },
];

describe('NetworkTopologyCard', () => {
  it('renders Control Plane, This PC, and real friend nodes with online count and click handler', () => {
    const onRun = vi.fn();
    render(
      <NetworkTopologyCard
        localGpu={localGpu}
        friends={friends}
        peerGpus={peerGpus}
        onSubmitJobToWorker={onRun}
      />,
    );

    expect(screen.getByText('Network Topology')).toBeTruthy();
    expect(screen.getByText('Control Plane')).toBeTruthy();
    expect(screen.getByText('This PC')).toBeTruthy();
    expect(screen.getByText('RTX 3050 Laptop')).toBeTruthy();
    expect(screen.getByText('jibin')).toBeTruthy();
    expect(screen.getByText('Meera')).toBeTruthy();
    expect(screen.getByText('1/2 online')).toBeTruthy();

    fireEvent.click(screen.getByText('jibin'));
    expect(onRun).toHaveBeenCalledWith('w-jibin');
  });
});
