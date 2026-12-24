import { z } from "zod";

export const email = z.string().trim().email("Enter a valid email address").max(254);
const passwordMinimum = 9;
export const passwordHint = `Use at least ${passwordMinimum} characters.`;
export const newPassword = z
  .string()
  .min(passwordMinimum, passwordHint)
  .refine(
    (password) =>
      encodeURIComponent(password).replace(/%[0-9A-F]{2}/g, "_").length <= 72,
    "Use a password of at most 72 UTF-8 bytes",
  );
const password = z.string().min(1, "Enter your password").max(72);
const resetFields = { password: newPassword, confirmation: z.string() };
const passwordsMatch = ({ password, confirmation }) => password === confirmation;
const confirmationError = { message: "Passwords must match", path: ["confirmation"] };

export const authSchemas = {
  login: z.object({ email, password }),
  signup: z.object({
    name: z.string().trim().min(1, "Enter your name").max(100),
    email,
    password: newPassword,
    confirmation: z.string(),
  }).refine(({ password, confirmation }) => password === confirmation, {
    message: "Passwords must match", path: ["confirmation"],
  }),
  "forgot-password": z.object({ email }),
  "local-demo-reset": z.object(resetFields).refine(passwordsMatch, confirmationError),
  "key-reset": z.object({
    ...resetFields,
    email,
    recovery_key: z.string().trim().length(43, "Enter the 43-character recovery key"),
  }).refine(passwordsMatch, confirmationError),
  "verify-email": z.object({ password }),
  "verify-google-email": z.object({}),
  "reset-password": z.object({}),
  "confirm-email-change": z.object({}),
};
