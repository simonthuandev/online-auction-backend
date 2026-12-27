import { createRequire } from 'node:module';
import bcrypt from 'bcryptjs';
import { loadEnv } from './env.mjs';
import { loadSeedUsers } from './seed-lib.mjs';

loadEnv();

if (process.env.NODE_ENV === 'production') {
  throw new Error('Development seed is disabled in production');
}

if (!process.env.SEED_PASSWORD) {
  throw new Error('SEED_PASSWORD must be configured in local env');
}

const require = createRequire(import.meta.url);
const { PrismaClient } = require('@prisma/client/auth/index.js');
const db = new PrismaClient();
const users = loadSeedUsers();
const password = await bcrypt.hash(process.env.SEED_PASSWORD, 10);

try {
  for (const user of users) {
    await db.user.upsert({
      where: { email: user.email },
      update: {},
      create: {
        id: user.id,
        email: user.email,
        password,
        name: user.name,
        role: user.role,
        avatarUrl: user.avatarUrl,
      },
    });
  }
  console.log(
    `Seed ready (${users.length} users). Emails: ${users.map((u) => u.email).join(', ')}; password: SEED_PASSWORD in local env.`,
  );
} finally {
  await db.$disconnect();
}
