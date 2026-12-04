import { MantineProvider } from '@mantine/core';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useState } from 'react';
import { BrowserRouter } from 'react-router';
import { SearchPage } from './search/SearchPage';
import { theme } from './theme';

export function makeQueryClient(): QueryClient {
  // No automatic retries: an error such as Qdrant not running shows at once, with its reason.
  return new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  });
}

export function App() {
  const [client] = useState(makeQueryClient);
  return (
    // "auto" follows the computer's light or dark setting until the toggle is used. The same default
    // is in public/assets/color-scheme.js, which sets it before the page is drawn.
    <MantineProvider theme={theme} defaultColorScheme="auto">
      <QueryClientProvider client={client}>
        <BrowserRouter>
          <SearchPage />
        </BrowserRouter>
      </QueryClientProvider>
    </MantineProvider>
  );
}
