import { Module } from '@nestjs/common';
import { AuthService } from './auth.service.js';
import { GoogleOAuthService } from './google-oauth.service.js';
import { PrismaModule } from '../prisma/prisma.module.js';
@Module({
  imports: [PrismaModule],
  providers: [AuthService, GoogleOAuthService],
  exports: [AuthService, GoogleOAuthService],
})
export class AuthModule {}
