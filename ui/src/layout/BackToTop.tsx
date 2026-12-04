import { Affix, Button, Transition } from '@mantine/core';
import { useWindowScroll } from '@mantine/hooks';
import { ArrowUpIcon } from './icons';

export const SHOW_AFTER_PX = 300; // About when the search form has scrolled out of view.

/** A button at the bottom right, once the page has scrolled down, that goes back to the top. */
export function BackToTop() {
  const [scroll, scrollTo] = useWindowScroll();
  return (
    <Affix position={{ bottom: 20, right: 20 }}>
      <Transition transition="slide-up" mounted={scroll.y > SHOW_AFTER_PX}>
        {(styles) => (
          <Button
            style={styles}
            radius="xl"
            leftSection={<ArrowUpIcon />}
            onClick={() => scrollTo({ y: 0 })}
          >
            Back to top
          </Button>
        )}
      </Transition>
    </Affix>
  );
}
