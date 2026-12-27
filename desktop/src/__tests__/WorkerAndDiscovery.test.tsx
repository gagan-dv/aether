import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HomeView } from '../components/HomeView';
import { ServerUrlControl } from '../components/ServerUrlControl';
import { SettingsView } from '../components/SettingsView';
import {
  ClusterSyncProvider,
  type ClusterSyncAdapter,
} from '../context/ClusterSyncContext';
import { getApiBaseUrl } from '../services/config';
import {
  getServerConnectionSnapshot,
  resetServerConnectionStore,
} from '../sync/serverConnectionStore';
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

beforeEach(() => {
  window.localStorage.clear();
  resetServerConnectionStore();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.localStorage.clear();
  resetServerConnectionStore();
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

    render(
      <ServerUrlControl
        inputId="lan-test-url"
        variant="drawer"
      />,
    );

    expect(scanMock).toHaveBeenCalledTimes(1);
    const pill = await screen.findByRole('button', {
      name: 'Use LAN control plane 192.168.1.42:8000',
    });
    expect(pill.textContent).toContain('Found on LAN: 192.168.1.42:8000');

    fireEvent.click(pill);

    await waitFor(() => {
      expect(getApiBaseUrl()).toBe('http://192.168.1.42:8000');
      expect(getServerConnectionSnapshot().savedUrl).toBe('http://192.168.1.42:8000');
    });
    const input = screen.getByLabelText('Server URL') as HTMLInputElement;
    expect(input.value).toBe('http://192.168.1.42:8000');
  });

  it('hides server/network controls behind collapsed Advanced / Developer section while keeping Start/Stop Worker accessible', () => {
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
        onClose={vi.fn()}
      />,
    );

    // Consumer surface keeps Identity and Start Worker directly visible, hiding developer/infra controls.
    expect(screen.queryByLabelText('Server URL')).toBeNull();
    expect(screen.queryByRole('tab', { name: 'Same Wi-Fi / LAN' })).toBeNull();
    expect(screen.queryByRole('tab', { name: 'Different Wi-Fi / Remote' })).toBeNull();
    expect(screen.queryByText(/python agent\.py/i)).toBeNull();
    expect(screen.queryByText(/Headless CLI/i)).toBeNull();
    const startBtn = screen.getByRole('button', { name: 'Start Worker' });
    fireEvent.click(startBtn);
    expect(onStart).toHaveBeenCalledTimes(1);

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
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText('Running')).toBeTruthy();
    expect(screen.queryByText(/DDP IP 192\.168\.1\.42/i)).toBeNull();
    expect(screen.queryByText(/PID 4242/i)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Stop Worker' }));
    expect(onStop).toHaveBeenCalledTimes(1);

    // Expanding Advanced / Developer reveals server URL, LAN/Remote mode, PID, DDP IP, and CLI command.
    fireEvent.click(screen.getByRole('button', { name: 'Advanced / Developer' }));
    expect(screen.getByLabelText('Server URL')).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Same Wi-Fi / LAN' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Different Wi-Fi / Remote' })).toBeTruthy();
    expect(screen.getByText(/Running · PID 4242/i)).toBeTruthy();
    expect(screen.getByText(/DDP IP 192\.168\.1\.42/i)).toBeTruthy();
    expect(screen.getByText(/python agent\.py --api-url/i)).toBeTruthy();
  });

  it('keeps Identity clean and reveals loopback DDP warning only inside Advanced / Developer', async () => {
    window.aetherDiscovery = {
      scan: vi.fn().mockResolvedValue([
        {
          ip: '192.168.1.42',
          port: 8000,
          url: 'http://192.168.1.42:8000',
          hostname: 'gpu-host',
          source: 'udp' as const,
        },
      ]),
    };

    const { rerender } = render(
      <SettingsView
        user={TEST_USER}
        localWorker={{
          worker_id: 'w-1',
          worker_name: 'alice-gpu',
          hostname: 'gpu-host',
          status: 'online',
          sharing_enabled: false,
          advertised_host: '127.0.0.1',
          ddp_interface: null,
          listen_port: 8765,
        }}
        managedWorkerStatus={STOPPED_WORKER}
        onSwitchServerUrl={vi.fn().mockResolvedValue(undefined)}
        onClose={vi.fn()}
      />,
    );

    const identityCard = screen.getByLabelText('Operator identity');
    expect(identityCard.textContent).toContain('Alice');
    expect(identityCard.textContent).toContain('alice@aether.dev');
    expect(identityCard.textContent).toContain('AETH-ALIC-1234');
    expect(identityCard.textContent).not.toContain('Local Worker');
    expect(
      screen.queryByText(
        'Loopback only — switch to LAN or mesh IP for multi-node DDP',
      ),
    ).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Advanced / Developer' }));
    expect(
      await screen.findByText(
        'Loopback only — switch to LAN or mesh IP for multi-node DDP',
      ),
    ).toBeTruthy();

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
        managedWorkerStatus={STOPPED_WORKER}
        onSwitchServerUrl={vi.fn().mockResolvedValue(undefined)}
        onClose={vi.fn()}
      />,
    );

    expect(
      screen.queryByText(
        'Loopback only — switch to LAN or mesh IP for multi-node DDP',
      ),
    ).toBeNull();
  });

  it('does not re-trigger LAN scan across ServerUrlControl rerenders', async () => {
    const scanMock = vi.fn().mockResolvedValue([]);
    window.aetherDiscovery = { scan: scanMock };

    const { rerender } = render(
      <ServerUrlControl
        inputId="inline-cb-url"
        variant="settings"
      />,
    );
    await waitFor(() => expect(scanMock).toHaveBeenCalledTimes(1));

    rerender(
      <ServerUrlControl
        inputId="inline-cb-url"
        variant="settings"
      />,
    );
    rerender(
      <ServerUrlControl
        inputId="inline-cb-url"
        variant="settings"
      />,
    );
    expect(scanMock).toHaveBeenCalledTimes(1);
  });

  it('renders Settings as a centered dialog dismissible by Close button, Escape, and mousedown-safe backdrop click', async () => {
    const onClose = vi.fn();
    const { container } = render(
      <SettingsView
        user={TEST_USER}
        localWorker={null}
        managedWorkerStatus={STOPPED_WORKER}
        onSwitchServerUrl={vi.fn().mockResolvedValue(undefined)}
        onClose={onClose}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: 'Settings' });
    const backdrop = container.querySelector('.settings-modal-backdrop')!;
    expect(dialog.getAttribute('aria-modal')).toBe('true');

    // Dragging mousedown from inside the dialog and releasing on backdrop must NOT close.
    fireEvent.mouseDown(dialog);
    fireEvent.click(backdrop);
    await new Promise((resolve) => window.setTimeout(resolve, 200));
    expect(onClose).toHaveBeenCalledTimes(0);

    fireEvent.click(screen.getByRole('button', { name: 'Close settings' }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));

    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(2));

    fireEvent.mouseDown(backdrop);
    fireEvent.click(backdrop);
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(3));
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

  it('toggles LAN vs Remote mode without dropping dirty input and calls onSwitchServerUrl when picking a LAN host', async () => {
    window.localStorage.setItem('aether.api_base_url', 'http://100.64.0.9:8000');
    resetServerConnectionStore();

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
      new Response(JSON.stringify({ status: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    const onSwitchServerUrl = vi.fn().mockResolvedValue(undefined);
    render(
      <ServerUrlControl
        inputId="mode-switch-url"
        variant="settings"
        onSwitchServerUrl={onSwitchServerUrl}
      />,
    );

    // Defaults to Remote for Tailscale 100.x.y.z host without auto-scanning LAN.
    const remoteTab = screen.getByRole('tab', { name: 'Different Wi-Fi / Remote' });
    const lanTab = screen.getByRole('tab', { name: 'Same Wi-Fi / LAN' });
    expect(remoteTab.getAttribute('aria-selected')).toBe('true');
    expect(scanMock).not.toHaveBeenCalled();
    expect(screen.getByText(/multi-node DDP requires Tailscale\/Headscale/i)).toBeTruthy();

    // Dirty input survives switching to LAN mode and back.
    const input = screen.getByLabelText('Server URL') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'https://unsaved.aether.dev' } });

    fireEvent.click(lanTab);
    expect(lanTab.getAttribute('aria-selected')).toBe('true');
    expect(input.value).toBe('https://unsaved.aether.dev');
    expect(screen.getByText(/Allow ports 8000\/9000\/29500-29699/i)).toBeTruthy();
    expect(scanMock).toHaveBeenCalledTimes(1);

    // Picking discovered LAN host invokes onSwitchServerUrl with that URL.
    const pill = await screen.findByRole('button', {
      name: 'Use LAN control plane 192.168.1.42:8000',
    });
    fireEvent.click(pill);
    await waitFor(() => {
      expect(onSwitchServerUrl).toHaveBeenCalledWith('http://192.168.1.42:8000');
    });

    fireEvent.click(remoteTab);
    expect(screen.queryByRole('button', { name: /Use LAN control plane/i })).toBeNull();
  });
});
