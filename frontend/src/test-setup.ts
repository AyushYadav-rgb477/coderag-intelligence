import "@testing-library/jest-dom/vitest";

import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Remove rendered components so that one test cannot affect the next.
afterEach(cleanup);
