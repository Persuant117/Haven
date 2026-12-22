(() => {
    function configure(video) {
        video.loop = true;
        video.playsInline = true;
    }

    function scan(node) {
        if (node.nodeType !== 1) return;

        if (node.matches("video")) {
            configure(node);
        }

        node.querySelectorAll("video").forEach(configure);
    }

    scan(document.documentElement);

    new MutationObserver(records => {
        for (const record of records) {
            record.addedNodes.forEach(scan);
        }
    }).observe(document.documentElement, {
        childList: true,
        subtree: true
    });

    console.info("[Haven] Automatic video replay enabled.");
})();