import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import toast from "react-hot-toast";
import { errorMessage, getPrivate, write } from "./api";

export function useTenantQuery(account, route, refetchInterval = false) {
  return useQuery({
    queryKey: ["tenant", account?.id, route],
    queryFn: () => getPrivate(route),
    enabled: Boolean(account?.id && route),
    refetchInterval,
  });
}

export function useTenantAction(account) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ method, route, data, headers }) =>
      write(method, route, data, { private: true, headers }),
    onSuccess: () =>
      client.invalidateQueries({ queryKey: ["tenant", account.id] }),
    onError: (error) => toast.error(errorMessage(error)),
  });
}
