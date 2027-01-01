import type {
  CreateJobPayload,
  CreateJobResponse,
  DdpBackend,
  JobDetail,
  PeerGpu,
  TrainingMode,
} from '../types/aether';
import { MAX_DDP_WORKERS, normalizeDatasetReference } from '../utils/domainPolicy';
import { computeBlobSha256 } from '../utils/format';

export type SubmitStage =
  | 'idle'
  | 'hashing'
  | 'creating'
  | 'uploading'
  | 'verifying';

export const SUBMIT_STAGE_LABEL: Record<Exclude<SubmitStage, 'idle'>, string> = {
  hashing: 'Computing SHA-256...',
  creating: 'Registering job...',
  uploading: 'Uploading project bundle...',
  verifying: 'Verifying SHA-256 checksum...',
};

export interface JobSubmissionInput {
  trainingMode: TrainingMode;
  ddpBackend: DdpBackend;
  targetWorkerId: string;
  selectedWorkerIds: string[];
  jobName: string;
  entryFile: string;
  requirementsFile: string;
  datasetReference: string;
  minVramMb: string;
  timeoutSeconds: string;
  archiveFile: File | null;
  archiveSha256: string | null;
}

export interface JobSubmissionAdapter {
  createJob: (payload: CreateJobPayload) => Promise<CreateJobResponse>;
  uploadJobArchive: (uploadUrl: string, file: File | Blob) => Promise<void>;
  completeJobUpload: (jobId: string) => Promise<JobDetail>;
}

export interface JobSubmissionDraft {
  signature: string;
  created: CreateJobResponse;
}

export function selectAvailablePeerDefaults(
  list: PeerGpu[],
  preselectedWorkerId: string | null | undefined,
  prevTargetWorkerId: string,
  prevSelectedWorkerIds: string[],
): { available: PeerGpu[]; targetWorkerId: string; selectedWorkerIds: string[] } {
  const available = list.filter((g) => g.availability === 'available');
  if (
    preselectedWorkerId &&
    available.some((g) => g.worker_id === preselectedWorkerId)
  ) {
    return {
      available,
      targetWorkerId: preselectedWorkerId,
      selectedWorkerIds: [preselectedWorkerId],
    };
  }
  if (available.length > 0) {
    return {
      available,
      targetWorkerId: available.some((g) => g.worker_id === prevTargetWorkerId)
        ? prevTargetWorkerId
        : available[0].worker_id,
      selectedWorkerIds: prevSelectedWorkerIds.filter((id) =>
        available.some((g) => g.worker_id === id),
      ),
    };
  }
  return { available, targetWorkerId: '', selectedWorkerIds: [] };
}

export function toggleDdpWorkerSelection(
  prev: string[],
  workerId: string,
): { next: string[]; error: string | null } {
  if (prev.includes(workerId)) {
    return { next: prev.filter((id) => id !== workerId), error: null };
  }
  if (prev.length >= MAX_DDP_WORKERS) {
    return {
      next: prev,
      error: `Distributed training supports at most ${MAX_DDP_WORKERS} workers.`,
    };
  }
  return { next: [...prev, workerId], error: null };
}

export function validateJobSubmission(input: JobSubmissionInput): string | null {
  if (input.trainingMode === 'single') {
    if (!input.targetWorkerId) {
      return 'Select an online friend GPU before submitting.';
    }
  } else if (input.selectedWorkerIds.length < 2) {
    return 'Select at least 2 online friend workers for Distributed (DDP).';
  } else if (input.selectedWorkerIds.length > MAX_DDP_WORKERS) {
    return `Distributed training supports at most ${MAX_DDP_WORKERS} workers.`;
  }

  if (!input.jobName.trim()) {
    return 'Enter a descriptive job name.';
  }
  const cleanEntry = input.entryFile.trim();
  if (!cleanEntry || !cleanEntry.toLowerCase().endsWith('.py')) {
    return 'Entry file must be a relative .py script path (e.g. train.py).';
  }
  if (!input.archiveFile) {
    return 'Choose a .zip or .tar.gz project bundle archive.';
  }

  const parsedVram = Number.parseInt(input.minVramMb, 10);
  const parsedTimeout = Number.parseInt(input.timeoutSeconds, 10);
  if (Number.isNaN(parsedVram) || parsedVram < 0) {
    return 'Min VRAM must be 0 or greater.';
  }
  if (Number.isNaN(parsedTimeout) || parsedTimeout < 5) {
    return 'Timeout must be at least 5 seconds.';
  }
  return null;
}

export function buildDraftSignature(
  input: JobSubmissionInput,
  sha256: string,
  archiveFile: File,
): string {
  const cleanName = input.jobName.trim();
  const cleanEntry = input.entryFile.trim();
  const cleanReqs = input.requirementsFile.trim();
  const cleanDatasetRef = normalizeDatasetReference(input.datasetReference);
  const parsedVram = Number.parseInt(input.minVramMb, 10);
  const parsedTimeout = Number.parseInt(input.timeoutSeconds, 10);
  const targetKey =
    input.trainingMode === 'single'
      ? input.targetWorkerId
      : input.selectedWorkerIds.join(',');
  return `${input.trainingMode}|${input.ddpBackend}|${targetKey}|${cleanName}|${cleanEntry}|${cleanReqs}|${cleanDatasetRef}|${parsedVram}|${parsedTimeout}|${archiveFile.name}|${sha256}|${archiveFile.size}`;
}

export function buildCreateJobPayload(
  input: JobSubmissionInput,
  sha256: string,
  archiveFile: File,
): CreateJobPayload {
  const cleanName = input.jobName.trim();
  const cleanEntry = input.entryFile.trim();
  const cleanReqs = input.requirementsFile.trim();
  const cleanDatasetRef = normalizeDatasetReference(input.datasetReference);
  const parsedVram = Number.parseInt(input.minVramMb, 10);
  const parsedTimeout = Number.parseInt(input.timeoutSeconds, 10);
  const configuration: Record<string, unknown> = {
    min_vram_mb: parsedVram,
    timeout_seconds: parsedTimeout,
    ...(cleanDatasetRef ? { dataset_reference: cleanDatasetRef } : {}),
  };

  if (input.trainingMode === 'single') {
    return {
      job_name: cleanName,
      training_mode: 'single',
      target_worker_id: input.targetWorkerId,
      ddp_backend: 'auto',
      entry_file: cleanEntry,
      requirements_file: cleanReqs || null,
      ...(cleanDatasetRef ? { dataset_reference: cleanDatasetRef } : {}),
      configuration,
      archive_filename: archiveFile.name,
      archive_sha256: sha256,
      archive_size_bytes: archiveFile.size,
    };
  }

  return {
    job_name: cleanName,
    training_mode: 'distributed',
    target_worker_ids: input.selectedWorkerIds,
    ddp_backend: input.ddpBackend,
    entry_file: cleanEntry,
    requirements_file: cleanReqs || null,
    ...(cleanDatasetRef ? { dataset_reference: cleanDatasetRef } : {}),
    configuration,
    archive_filename: archiveFile.name,
    archive_sha256: sha256,
    archive_size_bytes: archiveFile.size,
  };
}

export interface JobSubmissionRunner {
  submit: (
    input: JobSubmissionInput,
    callbacks: {
      onStage: (stage: SubmitStage) => void;
      onSha256: (sha256: string) => void;
    },
  ) => Promise<JobDetail>;
  resetDraft: () => void;
  getDraft: () => JobSubmissionDraft | null;
}

/**
 * Owns the 5-stage job submission and idempotent retry state machine (hashing -> creating -> uploading -> verifying).
 */
export function createJobSubmissionRunner(
  adapter: JobSubmissionAdapter,
  hashBlob: (blob: Blob) => Promise<string> = computeBlobSha256,
): JobSubmissionRunner {
  let draft: JobSubmissionDraft | null = null;

  return {
    resetDraft() {
      draft = null;
    },
    getDraft() {
      return draft;
    },
    async submit(input, { onStage, onSha256 }) {
      const archiveFile = input.archiveFile;
      if (!archiveFile) {
        throw new Error('Choose a .zip or .tar.gz project bundle archive.');
      }

      let sha256 = input.archiveSha256;
      if (!sha256) {
        onStage('hashing');
        sha256 = await hashBlob(archiveFile);
        onSha256(sha256);
      }

      const signature = buildDraftSignature(input, sha256, archiveFile);
      let created = draft?.signature === signature ? draft.created : null;
      const transferBridge =
        typeof window !== 'undefined' ? window.aetherTransfer : undefined;

      if (!created) {
        let transferBaseUrl: string | undefined;
        let stagedBundlePath: string | null = null;
        if (transferBridge) {
          const transferStatus = await transferBridge.start();
          if (!transferStatus.running || !transferStatus.transferBaseUrl) {
            throw new Error(
              transferStatus.error ||
                'Local P2P mesh transfer server failed to start (join Headscale/Tailscale first).',
            );
          }
          transferBaseUrl = transferStatus.transferBaseUrl;
          const bytes = new Uint8Array(await archiveFile.arrayBuffer());
          const staged = await transferBridge.stageBundle({
            filename: archiveFile.name,
            bytes,
          });
          stagedBundlePath = staged.bundlePath;
        }

        onStage('creating');
        const payload = buildCreateJobPayload(input, sha256, archiveFile);
        if (transferBaseUrl) {
          payload.transfer_base_url = transferBaseUrl;
        }
        created = await adapter.createJob(payload);
        if (transferBridge && stagedBundlePath && created.transfer_token) {
          await transferBridge.registerJob({
            jobId: created.job.job_id,
            transferToken: created.transfer_token,
            bundlePath: stagedBundlePath,
            expectedBundleSha256: sha256,
          });
        }
        draft = { signature, created };
      }

      if (created.upload_url && !created.transfer_base_url) {
        onStage('uploading');
        await adapter.uploadJobArchive(created.upload_url, archiveFile);
      }

      onStage('verifying');
      const verifiedJob = await adapter.completeJobUpload(created.job.job_id);
      draft = null;
      return verifiedJob;
    },
  };
}
