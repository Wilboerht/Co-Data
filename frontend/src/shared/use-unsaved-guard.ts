import { useEffect, type MutableRefObject } from "react";
import { useBlocker } from "react-router-dom";

export function useUnsavedGuard(
  dirty: boolean,
  message = "有未保存的修改，确定离开当前页面？",
  bypassRef?: MutableRefObject<boolean>,
) {
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    if (bypassRef?.current) {
      bypassRef.current = false;
      return false;
    }
    if (currentLocation.pathname === nextLocation.pathname) {
      return false;
    }
    return dirty;
  });

  useEffect(() => {
    if (blocker.state !== "blocked") return;
    if (window.confirm(message)) blocker.proceed();
    else blocker.reset();
  }, [blocker, message]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
}
