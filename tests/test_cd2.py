import importlib.util
from concurrent.futures import ThreadPoolExecutor

import grpc


def test_cd2_actual_grpc_wire_library_browsing():
    assert importlib.util.find_spec("cinebridge.cd2"), "CD2 adapter missing"
    from cinebridge.cd2 import CD2, MESSAGES

    server = grpc.server(ThreadPoolExecutor(max_workers=2))
    def listing(req, context):
        assert dict(context.invocation_metadata())["authorization"] == "Bearer test-token"
        yield MESSAGES["SubFilesReply"](
            subFiles=[
                MESSAGES["CloudDriveFile"](
                    name="Movie.mkv", fullPathName=req.path + "/Movie.mkv", size=123, isDirectory=False
                )
            ]
        )

    handlers = {
        "GetSubFiles": grpc.unary_stream_rpc_method_handler(
            listing,
            request_deserializer=MESSAGES["ListSubFileRequest"].FromString,
            response_serializer=lambda m: m.SerializeToString(),
        ),
    }
    server.add_generic_rpc_handlers(
        (grpc.method_handlers_generic_handler("clouddrive.CloudDriveFileSrv", handlers),)
    )
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        cd = CD2({"url": f"http://127.0.0.1:{port}", "token": "test-token"})
        assert cd.media_files("/Media/Movies")[0]["size"] == 123
        cd.close()
    finally:
        server.stop(0).wait()
