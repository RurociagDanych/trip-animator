/** Preloads and decodes photo images before a deterministic frame. */

export async function preloadAndDecodeImages(urls: readonly string[]): Promise<void> {
  const uniqueUrls = Array.from(new Set(urls.filter((u) => u.length > 0)));
  if (
    uniqueUrls.length === 0 ||
    typeof Image === "undefined" ||
    (typeof navigator !== "undefined" && /jsdom/i.test(navigator.userAgent))
  ) {
    return;
  }
  await Promise.all(
    uniqueUrls.map(
      (src) =>
        new Promise<void>((resolve) => {
          const img = new Image();
          const timer = window.setTimeout(resolve, 3000);
          const finish = () => {
            window.clearTimeout(timer);
            resolve();
          };
          img.onload = () => {
            if (typeof img.decode === "function") {
              void img.decode().then(finish, finish);
            } else {
              finish();
            }
          };
          img.onerror = finish;
          img.src = src;
        }),
    ),
  );
}
