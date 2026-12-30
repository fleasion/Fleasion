"""Module interceptors: the username and profile picture spoofers and the GUI's join hooks."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from fleasion.proxy.flow import FlowResponse, ProxyFlow, call_interceptor, response_after_hooks
from fleasion.proxy.http.encoding import decompress_body
from fleasion.proxy.http.responses import local_response, modified_request
from fleasion.proxy.roblox_hosts import GAMEJOIN_HOST, MODULE_API_HOSTS, is_module_api_request
from fleasion.proxy.session.exchange import Verdict

from .base import SessionFeature

if TYPE_CHECKING:
    from fleasion.proxy.session.exchange import Exchange


@runtime_checkable
class _BlockingInterceptor(Protocol):
    """An interceptor whose response hook may wait on the network, so it needs a thread."""

    def response_blocks(self, flow: ProxyFlow) -> bool: ...


class ModuleInterceptors(SessionFeature):
    """Hands game joins and profile API calls to the registered interceptors.

    Join requests run request hooks too, which may rewrite the request or
    answer it locally. Profile and thumbnail calls only run response hooks.
    """

    _flow: ProxyFlow | None = None

    async def prepare(self, exchange: Exchange) -> Verdict:
        self._flow = None
        interceptors = self.proxy.module_interceptors
        if not interceptors:
            return Verdict.FORWARD

        plain = decompress_body(exchange.body.payload, exchange.headers)
        if self.host == GAMEJOIN_HOST:
            return await self._prepare_join(exchange, plain)
        if is_module_api_request(self.host, exchange.path):
            self._flow = ProxyFlow(exchange.first_line, exchange.headers, plain, self.host)
        return Verdict.FORWARD

    async def _prepare_join(self, exchange: Exchange, plain: bytes) -> Verdict:
        flow = ProxyFlow(exchange.first_line, exchange.headers, plain, self.host)
        self._flow = flow
        original_headers = flow.request.headers.to_bytes_dict()
        for interceptor in list(self.proxy.module_interceptors):
            call_interceptor(interceptor, flow, response=False)

        # A hook may answer the join itself, such as for a blocked place
        if flow.drop_request:
            body = flow.drop_body
            if isinstance(body, str):
                body = body.encode('utf-8', errors='replace')
            return await self.context.answer(local_response(flow.drop_status_code, body))

        first_line = flow.request.get_modified_first_line(exchange.first_line)
        body = flow.request.raw_content
        headers = flow.request.headers.to_bytes_dict()
        if first_line == exchange.first_line and body == plain and headers == original_headers:
            return Verdict.FORWARD

        # Trailers may attest to the original request
        if exchange.had_trailers:
            msg = 'Cannot modify gamejoin requests carrying chunked trailers'
            raise ValueError(msg)
        exchange.outgoing = modified_request(first_line, headers, body)
        return Verdict.FORWARD

    async def rewrite_response(self, exchange: Exchange) -> None:
        flow = self._flow
        if flow is None or not self.proxy.module_interceptors:
            return
        if self.host != GAMEJOIN_HOST and self.host not in MODULE_API_HOSTS:
            return

        response = exchange.require_response()
        plain = decompress_body(response.payload, response.headers)
        flow.response = FlowResponse(response.first_line, plain)
        for interceptor in list(self.proxy.module_interceptors):
            hook = partial(call_interceptor, interceptor, flow, response=True)
            if isinstance(interceptor, _BlockingInterceptor) and interceptor.response_blocks(flow):
                await self.context.run_waiting(hook)
            else:
                hook()

        rewritten = response_after_hooks(flow)
        if rewritten is not None and rewritten.content != plain:
            response.replace_payload(rewritten.content)
