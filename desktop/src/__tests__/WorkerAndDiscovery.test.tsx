import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HomeView } from '../components/HomeView';
import { ServerUrlControl } from '../components/ServerUrlControl';
import { SettingsView } from '../components/SettingsView';
import {
  ClusterSyncProvider,
  type ClusterSyncAdapter,
} from '../context/ClusterSyncContext';
import type { JobDetail, User } from '../types/aether';
import type { ManagedWorkerStatus } from '../vite-env';

const TEST_USER: User = {
  id: 'u-1',
  name: 'Alice',
  email: 'alice@aether.dev',
  aether_id: 'AETH-ALIC-1234',
  node_label: 'alice-node',
  created_at: '2026-12-16T00:00:00Z',
};

const STOPPED_WORKER: ManagedWorkerStatus = {
  supported: true,
  running: false,
  state: 'stopped',
  pid: null,
  apiUrl: null,
  startedAt: null,
  exitCode: null,
  error: null,
  recentLogs: [],
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  delete window.aetherDiscovery;
  delete window.aetherWorker;
});

describe('LAN Auto-Discovery and Electron Managed Worker Controls', () => {
  it('scans LAN via aetherDiscovery and shows clickable Found on LAN pill in ServerUrlControl', async () => {
    const scanMock = vi.fn().mockResolvedValue([
      {
        ip: '192.168.1.42',
        port: 8000,
        url: 'http://192.168.1.42:8000',
        hostname: 'gpu-host',
        source: 'udp' as const,
      },
    ]);
    window.aetherDiscovery = { scan: scanMock };

    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ status: 'ok', service: 'aether-control-plane' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    const onActiveUrlChange = vi.fn();

    render(
      <ServerUrlControl
        inputId="lan-test-url"
        variant="drawer"
        onActiveUrlChange={onActiveUrlChange}
      />,
    );

    expect(scanMock).toHaveBeenCalledTimes(1);
    const pill = await screen.findByRole('button', {
      name: 'Use LAN control plane 192.168.1.42:8000',
    });
    expect(pill.textContent).toContain('Found on LAN: 192.168.1.42:8000');

    fireEvent.click(pill);

    await waitFor(() => {
      expect(onActiveUrlChange).toHaveBeenCalledWith('http://192.168.1.42:8000');
    });
    const input = screen.getByLabelText('Server URL') as HTMLInputElement;
    expect(input.value).toBe('http://192.168.1.42:8000');
  });

  it('renders interactive Local Worker Node start/stop controls and collapsible Headless CLI in SettingsView', () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    const onStop = vi.fn().mockResolvedValue(undefined);

    const { rerender } = render(
      <SettingsView
        user={TEST_USER}
        localWorker={null}
        managedWorkerStatus={STOPPED_WORKER}
        workerActionBusy={false}
        onStartManagedWorker={onStart}
        onStopManagedWorker={onStop}
        onSwitchServerUrl={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.queryByText(/python agent\.py/i)).toBeNull();
    const startBtn = screen.getByRole('button', { name: 'Start Worker' });
    fireEvent.click(startBtn);
    expect(onStart).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Headless CLI' }));
    expect(screen.getByText(/python agent\.py --api-url/i)).toBeTruthy();

    rerender(
      <SettingsView
        user={TEST_USER}
        localWorker={{
          worker_id: 'w-1',
          worker_name: 'alice-gpu',
          hostname: 'gpu-host',
          status: 'online',
          sharing_enabled: false,
          advertised_host: '192.168.1.42',
          ddp_interface: null,
          listen_port: 8765,
        }}
        managedWorkerStatus={{
          ...STOPPED_WORKER,
          running: true,
          state: 'running',
          pid: 4242,
          apiUrl: 'http://127.0.0.1:8000',
        }}
        workerActionBusy={false}
        onStartManagedWorker={onStart}
        onStopManagedWorker={onStop}
        onSwitchServerUrl={vi.fn().mockResolvedValue(undefined)}
      />,
    );

    expect(screen.getByText('Running · PID 4242')).toBeTruthy();
    expect(screen.getByText(/DDP IP 192\.168\.1\.42/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Stop Worker' }));
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it('exposes Start Worker button directly in HomeView header and triggers start callback', async () => {
    const adapter: ClusterSyncAdapter = {
      listJobs: vi.fn().mockResolvedValue({ sent_jobs: [], received_jobs: [] }),
      getJob: vi.fn().mockResolvedValue({} as JobDetail),
      getAllJobEvents: vi.fn().mockResolvedValue({ events: [] }),
      openJobLogStream: vi.fn(() => () => {}),
      respondToJob: vi.fn(),
      stopJob: vi.fn(),
      getAvailablePeerGpus: vi.fn().mockResolvedValue([]),
      getFriendsSnapshot: vi.fn().mockResolvedValue({
        friends: [],
        incoming_requests: [],
        outgoing_requests: [],
      }),
      getMyWorkersRaw: vi.fn().mockResolvedValue({
        workers: [],
        heartbeat_timeout_seconds: 30,
      }),
      toggleGpuSharing: vi.fn(),
    };

    const onStart = vi.fn().mockResolvedValue(undefined);
    render(
      <ClusterSyncProvider user={TEST_USER} adapter={adapter} pollIntervalMs={60_000}>
        <HomeView
          user={TEST_USER}
          managedWorkerStatus={STOPPED_WORKER}
          workerActionBusy={false}
          onStartManagedWorker={onStart}
          onStopManagedWorker={vi.fn().mockResolvedValue(undefined)}
          onSelectJob={vi.fn()}
          onNewJob={vi.fn()}
          onSubmitJobToWorker={vi.fn()}
          onOpenPeers={vi.fn()}
        />
      </ClusterSyncProvider>,
    );

    const startBtn = await screen.findByRole('button', { name: 'Start Worker' });
    fireEvent.click(startBtn);
    expect(onStart).toHaveBeenCalledTimes(1);
  });
});
