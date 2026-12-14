/* Synthetic host test for the Sleep Entry Rule in lamp_page.md. */
#include <stdbool.h>

static bool may_sleep(bool wake_in, bool keep_alive)
{
    return !wake_in && !keep_alive;
}

// Test: sleep_entry Verifies: LMP-2.1-02
int main(void)
{
    if (!may_sleep(false, false)) return 1;
    if (may_sleep(true, false)) return 2;
    if (may_sleep(false, true)) return 3;
    if (may_sleep(true, true)) return 4;
    return 0;
}
