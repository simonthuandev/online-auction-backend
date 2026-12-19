import { Module } from '@nestjs/common';
import { AuthService } from './auth.service.js';
import { AuthController } from './auth.controller.js';
import { GoogleOAuthService } from './google-oauth.service.js';
import { PrismaModule } from '../prisma/prisma.module.js';
@Module({
  imports: [PrismaModule],
  providers: [AuthService, GoogleOAuthService],
  controllers: [AuthController],
  exports: [AuthService, GoogleOAuthService],
})
export class AuthModule {}
