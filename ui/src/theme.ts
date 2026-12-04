import { createTheme, type MantineColorsTuple } from '@mantine/core';

// Dark mode uses GitHub's dark colours (its Primer design system): a near-black blue page, slightly
// lighter cards and inputs, soft grey borders and off-white text. Mantine reads these ten shades
// for dark mode: 0 text, 2 dimmed text, 3 placeholders, 4 borders, 5 hover, 6 cards and inputs,
// 7 the page.
const githubDark: MantineColorsTuple = [
  '#e6edf3',
  '#c9d1d9',
  '#9198a1',
  '#6e7681',
  '#3d444d',
  '#262c36',
  '#151b23',
  '#0d1117',
  '#010409',
  '#010409',
];

export const theme = createTheme({
  primaryColor: 'blue',
  colors: { dark: githubDark },
});
