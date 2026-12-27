import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { SubmitJobModal } from '../components/SubmitJobModal';
import type { CreateJobResponse, JobDetail, PeerGpu } from '../types/aether';
import { jobsApi } from '../services/jobsApi';
import { workersApi } from '../services/workersApi';

vi.mock('../services/workersApi', () => ({
  workersApi: {
    getAvailablePeerGpus: vi.fn(),
  },
}));

vi.mock('../services/jobsApi', () => ({
  jobsApi: {
    createJob: vi.fn(),
    uploadJobArchive: vi.fn(),
    completeJobUpload: vi.fn(),
  },
}));

const MOCK_GPUS: PeerGpu[] = [
  {
    id: 'gpu-1',
    worker_id: 'worker-alpha',
    worker_name: 'ryzen-box',
    owner_name: 'Alice',
    owner_aether_id: 'AETH-AAAA-1111',
    gpu_name: 'NVIDIA GeForce RTX 3050 Laptop GPU',
    free_vram_mb: 3840,
    total_vram_mb: 4096,
    utilization_percent: 4,
    availability: 'available',
    last_seen: '2026-12-15T12:00:00Z',
    advertised_host: '100.64.0.10',
  },
  {
    id: 'gpu-2',
    worker_id: 'worker-beta',
    worker_name: 'workstation-2',
    owner_name: 'Bob',
    owner_aether_id: 'AETH-BBBB-2222',
    gpu_name: 'NVIDIA GeForce RTX 4060',
    free_vram_mb: 7900,
    total_vram_mb: 8192,
    utilization_percent: 2,
    availability: 'available',
    last_seen: '2026-12-15T12:00:00Z',
    advertised_host: '100.64.0.20',
  },
];

function makeJobDetail(overrides: Partial<JobDetail> = {}): JobDetail {
  return {
    job_id: 'job-123',
    job_name: 'mnist-test',
    entry_file: 'train.py',
    training_mode: 'single',
    world_size: 1,
    ddp_backend: 'auto',
    master_addr: null,
    master_port: null,
    status: 'pending',
    sender_user_id: 'me',
    sender_name: 'Me',
    sender_aether_id: 'AETH-0000-0001',
    approver_user_id: 'user-a',
    approver_name: 'Alice',
    approver_aether_id: 'AETH-AAAA-1111',
    target_worker_id: 'worker-alpha',
    target_worker_name: 'ryzen-box',
    target_gpu_name: 'NVIDIA GeForce RTX 3050 Laptop GPU',
    approval_decision: 'pending',
    upload_verified: true,
    created_at: '2026-12-15T12:00:00Z',
    completed_at: null,
    requirements_file: null,
    configuration: {},
    runtime_metadata: {},
    phase_timings: null,
    cuda_oom_detected: false,
    error_message: null,
    worker_rank: null,
    approval: null,
    approvals: [],
    worker_assignment: null,
    workers: [],
    artifacts: [],
    ...overrides,
  };
}

function makeArchiveFile(name = 'job.zip'): File {
  const bytes = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0x14, 0x00]);
  const file = new File([bytes], name, { type: 'application/zip' });
  if (typeof file.arrayBuffer !== 'function') {
    Object.defineProperty(file, 'arrayBuffer', {
      value: async () => bytes.buffer.slice(0),
    });
  }
  return file;
}

describe('SubmitJobModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();

    const digestBytes = new Uint8Array(32).fill(0xab).buffer;
    Object.defineProperty(globalThis, 'crypto', {
      configurable: true,
      value: {
        subtle: {
          digest: vi.fn().mockResolvedValue(digestBytes),
        },
      },
    });

    vi.mocked(workersApi.getAvailablePeerGpus).mockResolvedValue(MOCK_GPUS);
    vi.mocked(jobsApi.uploadJobArchive).mockResolvedValue(undefined);
    vi.mocked(jobsApi.completeJobUpload).mockResolvedValue(makeJobDetail());
  });

  afterEach(() => {
    cleanup();
  });

  it('submits a single-GPU job with optional dataset_reference', async () => {
    const createResult: CreateJobResponse = {
      job: makeJobDetail({
        configuration: { dataset_reference: 's3://datasets/cifar10-v2' },
      }),
      upload_url: 'http://127.0.0.1:9000/aether-artifacts/upload',
      storage_key: 'jobs/job-123/input/job.zip',
    };
    vi.mocked(jobsApi.createJob).mockResolvedValue(createResult);

    const onJobCreated = vi.fn();
    render(
      <SubmitJobModal
        isOpen
        onClose={vi.fn()}
        onJobCreated={onJobCreated}
        onGoToPeers={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(workersApi.getAvailablePeerGpus).toHaveBeenCalledTimes(1);
    });

    fireEvent.change(screen.getByLabelText(/Job Name/i), {
      target: { value: 'cifar10-single-run' },
    });

    const datasetInput = screen.getByLabelText(/Dataset Reference/i);
    fireEvent.change(datasetInput, {
      target: { value: '  s3://datasets/cifar10-v2  ' },
    });

    const fileInput = document.getElementById(
      'submit-archive-file'
    ) as HTMLInputElement;
    const archive = makeArchiveFile();
    fireEvent.change(fileInput, { target: { files: [archive] } });

    const submitButton = await waitFor(() => {
      const btn = screen.getByRole('button', {
        name: /Submit & Upload/i,
      }) as HTMLButtonElement;
      expect(btn.disabled).toBe(false);
      return btn;
    });

    fireEvent.click(submitButton);

    await waitFor(() => {
      expect(jobsApi.createJob).toHaveBeenCalledTimes(1);
    });

    const payload = vi.mocked(jobsApi.createJob).mock.calls[0][0];
    expect(payload.training_mode).toBe('single');
    expect(payload.target_worker_id).toBe('worker-alpha');
    expect(payload.dataset_reference).toBe('s3://datasets/cifar10-v2');
    expect(payload.configuration?.dataset_reference).toBe(
      's3://datasets/cifar10-v2'
    );
    expect(payload.archive_sha256).toBe('ab'.repeat(32));

    expect(jobsApi.uploadJobArchive).toHaveBeenCalledWith(
      createResult.upload_url,
      archive
    );
    expect(jobsApi.completeJobUpload).toHaveBeenCalledWith('job-123');
    expect(onJobCreated).toHaveBeenCalledWith(
      expect.objectContaining({ job_id: 'job-123' })
    );
  });

  it('enforces >= 2 worker selection in Distributed (DDP) mode and displays advertised_host', async () => {
    const ddpResult: CreateJobResponse = {
      job: makeJobDetail({
        training_mode: 'distributed',
        world_size: 2,
      }),
      upload_url: 'http://127.0.0.1:9000/aether-artifacts/ddp',
      storage_key: 'jobs/job-123/input/ddp.zip',
    };
    vi.mocked(jobsApi.createJob).mockResolvedValue(ddpResult);

    render(
      <SubmitJobModal
        isOpen
        onClose={vi.fn()}
        onJobCreated={vi.fn()}
        onGoToPeers={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(workersApi.getAvailablePeerGpus).toHaveBeenCalledTimes(1);
    });

    fireEvent.change(screen.getByLabelText(/Job Name/i), {
      target: { value: 'imagenet-ddp-run' },
    });

    fireEvent.click(
      screen.getByRole('tab', { name: /Distributed \(DDP\)/i })
    );

    expect(document.body.textContent).toContain('100.64.0.10');
    expect(document.body.textContent).toContain('100.64.0.20');

    const fileInput = document.getElementById(
      'submit-archive-file'
    ) as HTMLInputElement;
    fireEvent.change(fileInput, {
      target: { files: [makeArchiveFile('ddp.zip')] },
    });

    // Wait for SHA-256 calculation to finish while still only 1 worker is selected.
    const submitButtonLocked = await waitFor(() => {
      const btn = screen.getByRole('button', {
        name: /Submit & Upload/i,
      }) as HTMLButtonElement;
      expect(btn.disabled).toBe(true);
      return btn;
    });

    const checkboxes = screen.getAllByRole('checkbox') as HTMLInputElement[];
    expect(checkboxes.filter((box) => box.checked)).toHaveLength(0);
    expect(submitButtonLocked.disabled).toBe(true);

    // Selecting only 1 peer still blocks submission (< 2 DDP workers).
    fireEvent.click(checkboxes[0]);
    expect(checkboxes.filter((box) => box.checked)).toHaveLength(1);
    expect(submitButtonLocked.disabled).toBe(true);

    // Selecting a 2nd peer unlocks DDP submission.
    fireEvent.click(checkboxes[1]);
    expect(checkboxes.filter((box) => box.checked)).toHaveLength(2);
    await waitFor(() => {
      expect(submitButtonLocked.disabled).toBe(false);
    });

    fireEvent.change(screen.getByLabelText(/Dataset Reference/i), {
      target: { value: 'imagenet-subset' },
    });
    fireEvent.click(submitButtonLocked);

    await waitFor(() => {
      expect(jobsApi.createJob).toHaveBeenCalledTimes(1);
    });

    const payload = vi.mocked(jobsApi.createJob).mock.calls[0][0];
    expect(payload.training_mode).toBe('distributed');
    expect(payload.target_worker_ids).toEqual(['worker-alpha', 'worker-beta']);
    expect(payload.ddp_backend).toBe('auto');
    expect(payload.dataset_reference).toBe('imagenet-subset');
  });

  it('ignores stale SHA-256 hash when a second file is selected before the first finishes hashing', async () => {
    let resolveFirstDigest!: (buf: ArrayBuffer) => void;
    let callCount = 0;
    const digestMock = vi.fn(() => {
      callCount += 1;
      if (callCount === 1) {
        return new Promise<ArrayBuffer>((resolve) => {
          resolveFirstDigest = resolve;
        });
      }
      return Promise.resolve(new Uint8Array(32).fill(0xcd).buffer);
    });
    Object.defineProperty(globalThis, 'crypto', {
      configurable: true,
      value: { subtle: { digest: digestMock } },
    });

    vi.mocked(jobsApi.createJob).mockResolvedValue({
      job: makeJobDetail(),
      upload_url: 'http://127.0.0.1:9000/aether-artifacts/upload',
      storage_key: 'jobs/job-123/input/file-b.zip',
    });

    render(
      <SubmitJobModal
        isOpen
        onClose={vi.fn()}
        onJobCreated={vi.fn()}
        onGoToPeers={vi.fn()}
      />,
    );
    await waitFor(() => expect(workersApi.getAvailablePeerGpus).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByLabelText(/Job Name/i), {
      target: { value: 'hash-race-test' },
    });

    const fileInput = document.getElementById('submit-archive-file') as HTMLInputElement;
    const fileA = makeArchiveFile('slow-a.zip');
    const fileB = makeArchiveFile('fast-b.zip');
    fireEvent.change(fileInput, { target: { files: [fileA] } });
    fireEvent.change(fileInput, { target: { files: [fileB] } });

    await waitFor(() => {
      expect(document.body.textContent).toContain('fast-b.zip');
      expect(document.body.textContent).toContain('cdcdcdcd');
    });

    // File A's slow hash finally resolves — must NOT overwrite File B's 'cd' digest.
    resolveFirstDigest(new Uint8Array(32).fill(0x11).buffer);
    await Promise.resolve();
    await Promise.resolve();

    const submitBtn = screen.getByRole('button', { name: /Submit & Upload/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(false);
    fireEvent.click(submitBtn);
    await waitFor(() => expect(jobsApi.createJob).toHaveBeenCalledTimes(1));
    expect(vi.mocked(jobsApi.createJob).mock.calls[0][0].archive_sha256).toBe('cd'.repeat(32));
  });

  it('keeps Submit disabled while hashing and after hash failure without double-hashing or submitting', async () => {
    let rejectDigest!: (err: Error) => void;
    const digestMock = vi.fn(
      () =>
        new Promise<ArrayBuffer>((_resolve, reject) => {
          rejectDigest = reject;
        }),
    );
    Object.defineProperty(globalThis, 'crypto', {
      configurable: true,
      value: { subtle: { digest: digestMock } },
    });

    render(
      <SubmitJobModal
        isOpen
        onClose={vi.fn()}
        onJobCreated={vi.fn()}
        onGoToPeers={vi.fn()}
      />,
    );
    await waitFor(() => expect(workersApi.getAvailablePeerGpus).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByLabelText(/Job Name/i), {
      target: { value: 'hash-fail-test' },
    });
    const fileInput = document.getElementById('submit-archive-file') as HTMLInputElement;
    fireEvent.change(fileInput, { target: { files: [makeArchiveFile('broken.zip')] } });

    const hashingBtn = await screen.findByRole('button', { name: /Computing SHA-256/i }) as HTMLButtonElement;
    expect(hashingBtn.disabled).toBe(true);
    fireEvent.submit(hashingBtn.closest('form')!);
    expect(jobsApi.createJob).not.toHaveBeenCalled();

    await waitFor(() => expect(digestMock).toHaveBeenCalledTimes(1));
    rejectDigest(new Error('disk read failed'));
    await screen.findByText(/Unable to read and hash the selected archive file/i);
    const submitBtn = screen.getByRole('button', { name: /Submit & Upload/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);
    fireEvent.submit(submitBtn.closest('form')!);
    expect(jobsApi.createJob).not.toHaveBeenCalled();
    expect(digestMock).toHaveBeenCalledTimes(1);
  });
});
