import {
  BadRequestException,
  ForbiddenException,
  HttpException,
  HttpStatus,
  Injectable,
  Logger,
  UnauthorizedException,
} from '@nestjs/common';
import type { Principal } from '@app/common';
import { createHash } from 'node:crypto';

export type CloudinaryUploadPurpose = 'product' | 'avatar' | 'kyc';

export interface CreateCloudinarySignatureInput {
  purpose: CloudinaryUploadPurpose;
}

export interface CloudinarySignatureResponse {
  cloudName: string;
  apiKey: string;
  timestamp: number;
  signature: string;
  folder: string;
  uploadUrl: string;
  allowedFormats: string[];
  maxFileSizeBytes: number;
}

const DEFAULT_BASE_FOLDER = 'online-auction';
const ALLOWED_FORMATS = ['jpg', 'jpeg', 'png', 'webp'] as const;
const MAX_FILE_SIZE_BYTES = 5 * 1024 * 1024;
const ADMIN_API_TIMEOUT_MS = 3000;

/** Issues short-lived Cloudinary signed upload parameters and ensures target folders exist. */
@Injectable()
export class CloudinaryService {
  private readonly logger = new Logger(CloudinaryService.name);
  private readonly ensuredFolders = new Set<string>();

  async createUploadSignature(
    principal: Pick<Principal, 'sub' | 'role'> | undefined,
    purpose: CloudinaryUploadPurpose,
  ): Promise<CloudinarySignatureResponse> {
    if (!principal?.sub) {
      throw new UnauthorizedException('Unauthenticated');
    }

    if (purpose !== 'product' && purpose !== 'avatar' && purpose !== 'kyc') {
      throw new BadRequestException('Invalid upload purpose');
    }

    if (
      purpose === 'product' &&
      principal.role !== 'SELLER' &&
      principal.role !== 'ADMIN'
    ) {
      throw new ForbiddenException(
        'Only SELLER or ADMIN can upload product images',
      );
    }

    const cloudName = process.env.CLOUDINARY_CLOUD_NAME?.trim();
    const apiKey = process.env.CLOUDINARY_API_KEY?.trim();
    const apiSecret = process.env.CLOUDINARY_API_SECRET?.trim();
    if (!cloudName || !apiKey || !apiSecret) {
      throw new HttpException(
        'FEATURE_NOT_IMPLEMENTED',
        HttpStatus.NOT_IMPLEMENTED,
      );
    }

    const baseFolder = this.normalizeBaseFolder(process.env.CLOUDINARY_FOLDER);
    const subfolder =
      purpose === 'avatar' ? 'avatars' : purpose === 'kyc' ? 'kyc' : 'products';
    const folder = `${baseFolder}/${subfolder}`;

    await this.ensureFolder(cloudName, apiKey, apiSecret, folder);

    const timestamp = Math.floor(Date.now() / 1000);
    const serializedParams = `allowed_formats=${ALLOWED_FORMATS.join(',')}&folder=${folder}&timestamp=${timestamp}&unique_filename=true`;
    const signature = createHash('sha1')
      .update(`${serializedParams}${apiSecret}`)
      .digest('hex');

    return {
      cloudName,
      apiKey,
      timestamp,
      signature,
      folder,
      uploadUrl: `https://api.cloudinary.com/v1_1/${encodeURIComponent(cloudName)}/image/upload`,
      allowedFormats: [...ALLOWED_FORMATS],
      maxFileSizeBytes: MAX_FILE_SIZE_BYTES,
    };
  }

  private normalizeBaseFolder(raw?: string): string {
    const segments = (raw ?? '')
      .split('/')
      .map((segment) => segment.trim())
      .filter(
        (segment) =>
          segment.length > 0 && segment !== '.' && segment !== '..',
      );
    return segments.length > 0 ? segments.join('/') : DEFAULT_BASE_FOLDER;
  }

  private async ensureFolder(
    cloudName: string,
    apiKey: string,
    apiSecret: string,
    folder: string,
  ): Promise<void> {
    const cacheKey = `${cloudName}:${folder}`;
    if (this.ensuredFolders.has(cacheKey)) {
      return;
    }

    const encodedPath = folder.split('/').map(encodeURIComponent).join('/');
    const endpoint = `https://api.cloudinary.com/v1_1/${encodeURIComponent(cloudName)}/folders/${encodedPath}`;
    const credentials = Buffer.from(`${apiKey}:${apiSecret}`).toString(
      'base64',
    );

    try {
      const response = await fetch(endpoint, {
        method: 'POST',
        headers: {
          Authorization: `Basic ${credentials}`,
        },
        signal: AbortSignal.timeout(ADMIN_API_TIMEOUT_MS),
      });

      if (response.ok) {
        this.ensuredFolders.add(cacheKey);
        return;
      }

      this.logger.warn(
        `Cloudinary folder creation returned HTTP ${response.status} for "${folder}"`,
      );
    } catch (error) {
      this.logger.warn(
        `Failed to ensure Cloudinary folder "${folder}": ${error instanceof Error ? error.message : String(error)}`,
      );
    }
  }
}
