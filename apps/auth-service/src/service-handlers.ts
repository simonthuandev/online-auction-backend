import {
  Injectable,
  OnModuleInit,
  UnauthorizedException,
  ForbiddenException,
} from '@nestjs/common';
import { HttpHandlers, EventHandlers, type AuthRequest } from '@app/common';
import { UsersService } from './users/users.service.js';
import { AuthService } from './auth/auth.service.js';
import {
  GoogleOAuthService,
  type GoogleAuthInput,
} from './auth/google-oauth.service.js';
import {
  SellerApplicationService,
  type ReviewSellerApplicationInput,
  type SubmitSellerApplicationInput,
} from './seller-application/seller-application.service.js';

/** Register service-owned business handlers here; infrastructure is already wired. */
@Injectable()
export class ServiceHandlers implements OnModuleInit {
  constructor(
    private readonly http: HttpHandlers,
    private readonly events: EventHandlers,
    private readonly users: UsersService,
    private readonly auth: AuthService,
    private readonly googleOAuth: GoogleOAuthService,
    private readonly sellerApplications: SellerApplicationService,
  ) {}

  onModuleInit() {
    this.http.register(
      'auth_post__api_auth_register',
      async (request: AuthRequest) => {
        const body = (request.body || {}) as {
          email: string;
          password: string;
          name: string;
        };
        return this.auth.register(body);
      },
    );

    this.http.register(
      'auth_post__api_auth_login',
      async (request: AuthRequest) => {
        const body = (request.body || {}) as {
          email: string;
          password: string;
        };
        return this.auth.login(body);
      },
    );

    this.http.register(
      'auth_post__api_auth_refresh',
      async (request: AuthRequest) => {
        const { refreshToken } = (request.body || {}) as {
          refreshToken: string;
        };
        return this.auth.refresh(refreshToken);
      },
    );

    this.http.register(
      'auth_post__api_auth_logout',
      async (request: AuthRequest) => {
        const { refreshToken } = (request.body || {}) as {
          refreshToken: string;
        };
        return this.auth.logout(refreshToken);
      },
    );

    this.http.register(
      'auth_get__api_auth_google_url',
      async (request: AuthRequest) => {
        const redirectUri =
          typeof request.query.redirectUri === 'string'
            ? request.query.redirectUri
            : undefined;
        const state =
          typeof request.query.state === 'string'
            ? request.query.state
            : undefined;
        return this.googleOAuth.getAuthorizeUrl(redirectUri, state);
      },
    );

    this.http.register(
      'auth_post__api_auth_google',
      async (request: AuthRequest) => {
        const body = (request.body || {}) as GoogleAuthInput;
        return this.auth.loginWithGoogle(body);
      },
    );

    this.http.register('auth_get__api_auth_me', async (request: AuthRequest) => {
      const userId = request.principal?.sub;
      if (!userId) {
        throw new UnauthorizedException('Unauthenticated');
      }
      return this.users.getProfile(userId);
    });

    this.http.register('auth_patch__api_auth_me', async (request: AuthRequest) => {
      const userId = request.principal?.sub;
      if (!userId) {
        throw new UnauthorizedException('Unauthenticated');
      }
      return this.users.updateProfile(userId, request.body);
    });

    this.http.register(
      'auth_get__api_admin_users',
      async (request: AuthRequest) => {
        const adminId = request.principal?.sub;
        const role = request.principal?.role;
        if (!adminId) {
          throw new UnauthorizedException('Unauthenticated');
        }
        if (role !== 'ADMIN') {
          throw new ForbiddenException('Admin access required');
        }
        return this.users.listUsers(request.query || {});
      },
    );

    this.http.register(
      'auth_patch__api_admin_users_id_role',
      async (request: AuthRequest) => {
        const adminId = request.principal?.sub;
        const role = request.principal?.role;
        if (!adminId) {
          throw new UnauthorizedException('Unauthenticated');
        }
        if (role !== 'ADMIN') {
          throw new ForbiddenException('Admin access required');
        }
        const targetUserId = String(request.params.id);
        const { role: newRole } = (request.body || {}) as {
          role: 'USER' | 'SELLER' | 'ADMIN';
        };
        return this.users.updateUserRole(adminId, targetUserId, newRole);
      },
    );

    this.http.register(
      'auth_patch__api_admin_users_id_status',
      async (request: AuthRequest) => {
        const adminId = request.principal?.sub;
        const role = request.principal?.role;
        if (!adminId) {
          throw new UnauthorizedException('Unauthenticated');
        }
        if (role !== 'ADMIN') {
          throw new ForbiddenException('Admin access required');
        }
        const targetUserId = String(request.params.id);
        const { isActive } = (request.body || {}) as { isActive: boolean };
        return this.users.updateUserStatus(adminId, targetUserId, isActive);
      },
    );

    this.http.register(
      'auth_get__api_users_id_public',
      async (request: AuthRequest) => {
        const targetUserId = String(request.params.id);
        return this.users.getPublicProfile(targetUserId);
      },
    );

    this.http.register(
      'auth_get__internal_auth_users_id_contact',
      async (request: AuthRequest) => {
        const targetUserId = String(request.params.id);
        return this.users.getContactById(targetUserId);
      },
    );

    this.http.register(
      'auth_get__internal_auth_notification_admin-recipients',
      async () => this.users.getActiveAdminRecipientIds(),
    );

    this.http.register(
      'auth_post__api_seller-applications',
      async (request: AuthRequest) => {
        if (!request.principal) {
          throw new UnauthorizedException('Unauthenticated');
        }
        return this.sellerApplications.submitApplication(
          request.principal,
          request.body as SubmitSellerApplicationInput,
          request.requestId,
        );
      },
    );

    this.http.register(
      'auth_get__api_seller-applications_me',
      async (request: AuthRequest) => {
        if (!request.principal) {
          throw new UnauthorizedException('Unauthenticated');
        }
        return this.sellerApplications.getMyApplication(request.principal);
      },
    );

    this.http.register(
      'auth_get__api_admin_seller-applications',
      async (request: AuthRequest) => {
        if (!request.principal) {
          throw new UnauthorizedException('Unauthenticated');
        }
        return this.sellerApplications.listApplications(
          request.principal,
          request.query || {},
        );
      },
    );

    this.http.register(
      'auth_patch__api_admin_seller-applications_id_review',
      async (request: AuthRequest) => {
        if (!request.principal) {
          throw new UnauthorizedException('Unauthenticated');
        }
        return this.sellerApplications.reviewApplication(
          String(request.params.id),
          request.principal,
          request.body as ReviewSellerApplicationInput,
          request.requestId,
        );
      },
    );
  }
}
