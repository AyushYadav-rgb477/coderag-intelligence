const REPOSITORY_URL = "https://github.com/AyushYadav-rgb477/coderag-intelligence";

export function App() {
  return (
    <div className="min-h-dvh bg-stone-50 text-stone-900 dark:bg-stone-950 dark:text-stone-100">
      <main className="mx-auto max-w-2xl px-6 py-16 sm:py-24">
        <h1 className="text-3xl font-semibold tracking-tight text-balance sm:text-4xl">
          CodeRAG Intelligence
        </h1>
        <p className="mt-4 text-lg leading-relaxed text-stone-700 dark:text-stone-300">
          Ask questions about a codebase and get answers that cite the exact files and lines.
        </p>
        <p className="mt-8 border-t border-stone-300 pt-6 text-stone-700 dark:border-stone-700 dark:text-stone-300">
          This project is in early development. Indexing and chat are not available yet.
        </p>
        <a
          href={REPOSITORY_URL}
          className="mt-4 inline-block rounded-sm font-medium text-teal-700 underline underline-offset-4 hover:text-teal-900 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-teal-600 dark:text-teal-300 dark:hover:text-teal-100"
        >
          Follow progress on GitHub
        </a>
      </main>
    </div>
  );
}
