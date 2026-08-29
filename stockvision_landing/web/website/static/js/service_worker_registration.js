(function () {
  "use strict";

  if (!("serviceWorker" in navigator)) {
    return;
  }

  window.addEventListener("load", async function () {
    try {
      const registration = await navigator.serviceWorker.register(
        "/service-worker.js",
        {
          scope: "/",
          updateViaCache: "none",
        },
      );
      await registration.update();
    } catch (error) {
      console.warn("StockVision service worker could not be updated.", error);
    }
  });
})();
