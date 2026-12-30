// Match the native hook contract: multiple subscribers, middleware chaining
// for pre-step, and a distinct disposer for every registration.
export function subscribe(handlers) {
  const lists = new Map();
  return (name, fn, {prepend=false}={}) => {
    if (!lists.has(name)) {
      const listeners=[];
      lists.set(name,listeners);
      handlers[name] = (...args) => {
        const current = listeners.slice();
        if (name==='agent/pre-step') {
          const [step,next] = args;
          return current.reduceRight((run,handler)=>()=>handler(step,run),next)();
        }
        let result;
        for (const handler of current) result=handler(...args);
        return result;
      };
    }
    const listeners = lists.get(name);
    if (prepend) listeners.unshift(fn);
    else listeners.push(fn);
    return () => {
      const index = listeners.indexOf(fn);
      if (index>=0) listeners.splice(index,1);
    };
  };
}
