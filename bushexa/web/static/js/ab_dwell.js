/* A/B 테스트 화면에 머무른 시간 — 화면을 연 뒤 처음 벗어날 때까지의 시간을 한 번 보낸다.
 *
 * <script src="…/ab_dwell.js" data-url="/timetable/event" data-variant="a" defer>
 *   - 벗어남 = 탭 전환·닫기·다른 화면으로 이동. 휴대전화는 앱을 바꾼 뒤 그대로 끝나는 일이 많아 이때 보내야 남는다.
 *   - 뒤에서 열린 탭은 처음 보인 때부터 잰다. 돌아와서 다시 본 시간은 세지 않는다.
 *   - 새로고침 없이 방식을 바꾸는 화면(/info)은 document 에 "ab:switch"(detail = 새 방식)를 보내면
 *     그때까지를 앞 방식으로 보내고 새 방식을 처음부터 잰다.
 * 시간만 보낸다(식별 정보 없음). 실패해도 무시. 구간으로 묶는 일은 서버(services/ab_dwell.py)가 한다.
 */
(function () {
    "use strict";
    var conf = document.currentScript.dataset;
    var variant = conf.variant;
    var start = null;
    var sent = false;

    function visible() { return document.visibilityState === "visible"; }

    function send() {
        if (sent || start === null) return;
        sent = true;
        try {
            navigator.sendBeacon(conf.url, new URLSearchParams({
                e: "dwell", v: variant, ms: Math.round(performance.now() - start)
            }));
        } catch (e) { /* 집계 실패는 무시 */ }
    }

    if (visible()) start = performance.now();
    document.addEventListener("visibilitychange", function () {
        if (!visible()) send();
        else if (start === null) start = performance.now();
    });
    window.addEventListener("pagehide", send);
    document.addEventListener("ab:switch", function (ev) {
        send();
        variant = ev.detail;
        start = performance.now();
        sent = false;
    });
})();
