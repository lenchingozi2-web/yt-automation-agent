type R2BucketLike = {
  list(options?: Record<string, unknown>): Promise<{ objects: Array<{ key: string; size: number; uploaded?: Date | string }>; truncated: boolean; cursor?: string }>;
  put(key: string, value: ArrayBuffer | ArrayBufferView | ReadableStream | string, options?: { httpMetadata?: { contentType?: string } }): Promise<unknown>;
  delete(key: string): Promise<void>;
};

type WorkerEnv = {
  CUSTOM_ASSETS?: R2BucketLike;
};

let workerEnv: WorkerEnv | undefined;

export function setWorkerEnv(env: WorkerEnv): void {
  workerEnv = env;
}

export function customAssetsBucket(): R2BucketLike | undefined {
  return workerEnv?.CUSTOM_ASSETS;
}
