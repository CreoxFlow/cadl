// CADL v16.0.0 Flagship Showcase — Unreal Engine 5 Swarm Actor Implementation
#include "CadlSwarmActor.h"
#include "CadlBlueprintLibrary.h"
#include "GameFramework/PlayerController.h"

ACadlSwarmActor::ACadlSwarmActor()
{
    PrimaryActorTick.bCanEverTick = true;

    SwarmISM = CreateDefaultSubobject<UInstancedStaticMeshComponent>(TEXT("SwarmISM"));
    RootComponent = SwarmISM;

    CadlSim = CreateDefaultSubobject<UCadlSimulationComponent>(TEXT("CadlSim"));
    CadlSim->bEnableHotReload = true;
    CadlSim->bEnableRewind = true;
    CadlSim->MaxRewindFrames = 256;
}

void ACadlSwarmActor::BeginPlay()
{
    Super::BeginPlay();

    InstanceTransforms.SetNumUninitialized(InstanceCount);
    for (int32 i = 0; i < InstanceCount; ++i)
    {
        FVector Pos((i % 100 - 50) * 15.0f, ((i / 100) % 100 - 50) * 15.0f, (i / 10000) * 30.0f);
        InstanceTransforms[i] = FTransform(FRotator::ZeroRotator, Pos, FVector(0.35f));
    }
    SwarmISM->AddInstances(InstanceTransforms, false);
}

void ACadlSwarmActor::Tick(float DeltaTime)
{
    Super::Tick(DeltaTime);

    // Hold 'R' in PIE to rewind CADL @persist simulation state smoothly
    if (APlayerController* PC = GetWorld() ? GetWorld()->GetFirstPlayerController() : nullptr)
    {
        if (PC->IsInputKeyDown(EKeys::R))
        {
            CadlSim->RewindFrames(1);
            return;
        }
    }

    ElapsedTime += DeltaTime;
    FVector Attractor = UCadlBlueprintLibrary::Cadl_swarm_attractor_orbit(ElapsedTime, OrbitRadius);
    LastChecksum = UCadlBlueprintLibrary::Cadl_swarm_step_batch(
        InstanceCount, DeltaTime, Cohesion,
        static_cast<float>(Attractor.X),
        static_cast<float>(Attractor.Y),
        static_cast<float>(Attractor.Z)
    );

    // Update visible ISM transforms around the CADL-computed attractor orbit
    const int32 UpdateBatch = FMath::Min(InstanceCount, 100000);
    for (int32 i = 0; i < UpdateBatch; ++i)
    {
        FVector Loc = InstanceTransforms[i].GetLocation();
        Loc = FMath::VInterpTo(Loc, Attractor + FVector((i % 40 - 20) * 12.0f, ((i / 40) % 40 - 20) * 12.0f, 0.0f), DeltaTime, Cohesion);
        InstanceTransforms[i].SetLocation(Loc);
    }
    SwarmISM->BatchUpdateInstancesTransforms(0, InstanceTransforms, false, true, true);
}
